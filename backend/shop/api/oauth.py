"""AI apps sign in to a buyer's account over OAuth 2.1 (django-oauth-toolkit does the protocol).

The app registers itself, then opens `authorize` in the buyer's browser. That hands the request to the React
/connect page, which sends the buyer through the normal login if needed and asks them to allow the app;
`Connect` checks the request again and answers. The app swaps the code for tokens at DOT's `token` view."""
import json
from collections.abc import Mapping
from datetime import timedelta
from urllib.parse import urlsplit

from django.http import HttpResponseRedirect, JsonResponse
from django.urls import path
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from oauth2_provider import views as dot
from oauth2_provider.exceptions import OAuthToolkitError
from oauth2_provider.models import get_application_model
from oauth2_provider.oauth2_validators import is_valid_resource_uri
from oauth2_provider.views.mixins import OAuthLibMixin
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ..auth import AppRegisterThrottle, AppTokenThrottle, ExpiringTokenAuthentication, borrows_shop_name

UNUSED_APP_TTL = timedelta(days=1)


def authorize(request):
    # The page is the React app's; the query is the app's request, passed on untouched, and Connect checks it.
    query = request.META.get("QUERY_STRING", "")
    return HttpResponseRedirect(f"/connect?{query}" if query else "/connect")


class Connect(OAuthLibMixin, APIView):
    """GET: what the /connect page shows about the app asking. POST {"allow": true|false}: the signed-in buyer's
    answer. Both read the app's request from the query string and answer {"redirect": url} once the browser
    should go back to the app (with a code, or with an error the app understands)."""
    # The buyer's own site login only: an AI app's token must not connect more apps without the buyer.
    authentication_classes = [ExpiringTokenAuthentication]
    permission_classes = [IsAuthenticated]

    def authorization(self, request):
        """The app's request, checked by oauthlib. A bad app or return address gets an error here, never a
        redirect, so this page can't send a buyer to a site the app didn't register."""
        try:
            scopes, credentials = self.validate_authorization_request(request._request)
        except OAuthToolkitError as error:
            redirect, response = self.error_response(error)
            if redirect:
                return None, None, Response({"redirect": response["url"]})
            raise ValidationError(error.oauthlib_error.description or "This app's sign-in request is not valid.")
        resources = request.query_params.getlist("resource")  # RFC 8707; oauthlib leaves it to DOT's own view
        if not all(is_valid_resource_uri(r) for r in resources):
            raise ValidationError("This app asked for an address that is not valid.")
        if resources:
            credentials["resource"] = resources
        return scopes, credentials, None

    def get(self, request):
        scopes, credentials, done = self.authorization(request)
        if done:
            return done
        app = get_application_model().objects.get(client_id=credentials["client_id"])
        name = app.name or "An AI app"
        return Response({
            "title": f"Connect {name} to your Haat account?",
            "lead": f"{name} wants to browse the shop, use your cart and place cash-on-delivery orders as "
                    f"{request.user.username}.",
            # A look-alike app can copy a name, not where the buyer lands after allowing it.
            "returns_to": f"After you answer, you go back to {urlsplit(credentials['redirect_uri']).hostname}.",
        })

    def post(self, request):
        scopes, credentials, done = self.authorization(request)
        if done:
            return done
        try:
            uri, _, _, _ = self.create_authorization_response(
                request._request, " ".join(scopes), credentials, allow=isinstance(request.data, Mapping) and request.data.get("allow") is True)
        except OAuthToolkitError as error:  # "Don't allow" lands here too, as access_denied
            redirect, response = self.error_response(error)
            if not redirect:
                raise ValidationError(error.oauthlib_error.description or "This app's sign-in request is not valid.")
            uri = response["url"]
        return Response({"redirect": uri})


# DOT marks its views csrf_exempt on dispatch; overriding dispatch drops that, so each override marks it again.
@method_decorator(csrf_exempt, name="dispatch")
class IpLimited:
    """POSTs per IP (`ip_throttle`) for DOT's plain Django views, which DRF's throttles don't reach."""
    ip_throttle = AppTokenThrottle

    def dispatch(self, request, *args, **kwargs):
        if request.method == "POST":
            throttle = self.ip_throttle()
            if not throttle.allow_request(request, self):
                res = JsonResponse({"error": "too_many_requests",
                                    "error_description": "Too many requests from here. Try again later."}, status=429)
                res["Retry-After"] = str(int(throttle.wait() or 60))
                return res
        return super().dispatch(request, *args, **kwargs)


class Token(IpLimited, dot.TokenView):
    pass


class RevokeToken(IpLimited, dot.RevokeTokenView):
    pass


@method_decorator(csrf_exempt, name="dispatch")
class AppRegistration(IpLimited):
    """DOT's self-registration (RFC 7591 register/ and its RFC 7592 updates), refusing names that pass as the
    shop's own, grant types other than a buyer's sign-in and, for new apps, more than the app_register rate per IP."""
    ip_throttle = AppRegisterThrottle
    GRANT_TYPES = {"authorization_code", "refresh_token"}  # what the metadata advertises; DOT would take more

    def dispatch(self, request, *args, **kwargs):
        if request.method in ("POST", "PUT"):
            try:
                data = json.loads(request.body)
            except ValueError:
                data = None  # DOT answers bad JSON itself
            if isinstance(data, dict) and borrows_shop_name(data.get("client_name")):
                return self.refuse("An app can't use the shop's name. Pick another.")
            grants = data.get("grant_types") if isinstance(data, dict) else None
            if isinstance(grants, list) and not set(map(str, grants)) <= self.GRANT_TYPES:
                return self.refuse("Apps sign in for a buyer only: grant_types authorization_code and refresh_token.")
        return super().dispatch(request, *args, **kwargs)

    @staticmethod
    def refuse(description):
        return JsonResponse({"error": "invalid_client_metadata", "error_description": description}, status=400)


class Register(AppRegistration, dot.DynamicClientRegistrationView):
    def post(self, request, *args, **kwargs):
        # Apps that registered but no buyer ever connected go after a day, so sign-up spam can't pile up.
        App = get_application_model()
        App.objects.filter(registration_source=App.RegistrationSource.DCR, created__lt=timezone.now() - UNUSED_APP_TTL,
                           grant=None, refreshtoken=None,
                           ).exclude(accesstoken__user__isnull=False).delete()  # its registration token has no user
        return super().post(request, *args, **kwargs)


class RegisterManagement(AppRegistration, dot.DynamicClientRegistrationManagementView):
    pass


# The URL names are DOT's: its metadata view finds the endpoints by them.
urlpatterns = [
    path("authorize/", authorize, name="authorize"),
    path("connect/", Connect.as_view(), name="connect"),
    path("token/", Token.as_view(), name="token"),
    path("revoke_token/", RevokeToken.as_view(), name="revoke-token"),
    # Apps register themselves (RFC 7591), as in DOT's dcr_urlpatterns
    path("register/", Register.as_view(), name="dcr-register"),
    path("register/<str:client_id>/", RegisterManagement.as_view(), name="dcr-register-management"),
]
