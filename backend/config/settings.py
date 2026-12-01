import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# Safe by default: debug only when asked for, and no shared fallback key outside debug.
DEBUG = os.environ.get('DJANGO_DEBUG') == '1'
SECRET_KEY = os.environ.get('DJANGO_SECRET_KEY') or ('dev-only-insecure-key' if DEBUG else None)
if not SECRET_KEY:
    raise ImproperlyConfigured('Set DJANGO_SECRET_KEY (or DJANGO_DEBUG=1 for local development).')

ALLOWED_HOSTS = os.environ.get('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')

if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30  # raise to a year, add includeSubDomains, once HTTPS is proven
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    # Behind a TLS-terminating proxy, trust its X-Forwarded-Proto, or SSL redirect loops.
    # The proxy must overwrite that header from clients.
    if os.environ.get('DJANGO_NUM_PROXIES', '0') != '0':
        SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'rest_framework.authtoken',
    'oauth2_provider',
    'shop',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'

TEMPLATES = [{  # admin only
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [BASE_DIR / 'templates'],  # admin/base_site.html: branding and styles on every admin page
    'APP_DIRS': True,
    'OPTIONS': {
        'context_processors': [
            'django.template.context_processors.request',
            'django.contrib.auth.context_processors.auth',
            'django.contrib.messages.context_processors.messages',
        ],
    },
}]

DATABASES = {'default': {
    'ENGINE': 'django.db.backends.postgresql',
    'NAME': os.environ.get('POSTGRES_DB', 'haat'),
    'USER': os.environ.get('POSTGRES_USER', ''),
    'PASSWORD': os.environ.get('POSTGRES_PASSWORD', ''),
    'HOST': os.environ.get('POSTGRES_HOST', ''),  # empty = local Unix socket
    'PORT': os.environ.get('POSTGRES_PORT', ''),
    'CONN_MAX_AGE': 60,  # reuse a worker's connection across requests instead of reconnecting each time
    'CONN_HEALTH_CHECKS': True,  # drop a connection the server closed before reusing it
}}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': f'django.contrib.auth.password_validation.{v}'}
    for v in ['UserAttributeSimilarityValidator', 'MinimumLengthValidator',
              'CommonPasswordValidator', 'NumericPasswordValidator']
]
# `manage.py test` only: the real hasher is slow on purpose, which only slows the suite.
if sys.argv[1:2] == ['test']:
    PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Dhaka'  # a Bangladeshi shop: order dates and "today" in the admin
USE_I18N = True
USE_TZ = True
STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'  # `manage.py collectstatic` target, for admin CSS in production
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Keep sessions server-side: they hold the cart and guest orders, and logout's flush must kill old
# cookies. Signed-cookie sessions would let a saved cookie replay a guest's orders after logout.
SESSION_ENGINE = 'django.contrib.sessions.backends.db'

# Throttle and admin-lockout counters live here. Every worker must share them, so set REDIS_URL
# whenever more than one process serves the site; local memory is per process and resets on restart.
CACHES = {'default': {'BACKEND': 'django.core.cache.backends.redis.RedisCache', 'LOCATION': os.environ['REDIS_URL']}
          if os.environ.get('REDIS_URL') else {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}

# Errors and security events (admin lockouts) go to stdout, where the process manager collects them.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {'console': {'class': 'logging.StreamHandler'}},
    'loggers': {
        'django': {'handlers': ['console'], 'level': 'INFO' if DEBUG else 'WARNING'},
        'shop': {'handlers': ['console'], 'level': 'INFO'},
    },
}


# Mail carries the links that add a guest order to the account with its email. Dev prints them to the console.
if DEBUG:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'localhost')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS', '1') == '1'
EMAIL_TIMEOUT = 10  # sign-in waits on the send; a hung server must not hang it
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'Haat <no-reply@localhost>')

# Frontend talks to /api via the Vite dev proxy, so no CORS setup needed.
REST_FRAMEWORK = {
    # The site's login tokens ("Token …"), then AI apps' OAuth tokens ("Bearer …", see OAUTH2_PROVIDER)
    'DEFAULT_AUTHENTICATION_CLASSES': ['shop.auth.ExpiringTokenAuthentication', 'shop.auth.OAuth2Authentication'],
    'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.AllowAny'],
    'EXCEPTION_HANDLER': 'shop.api.errors.exception_handler',  # adds `message` to every error
    # The browsable HTML API is a dev tool; production speaks JSON only.
    'DEFAULT_RENDERER_CLASSES': ['rest_framework.renderers.JSONRenderer']
                                + (['rest_framework.renderers.BrowsableAPIRenderer'] if DEBUG else []),
    'DEFAULT_THROTTLE_CLASSES': [
        # DRF's own, but counting an IPv6 client by its /64 (shop.auth.client_ident)
        'shop.auth.AnonThrottle',
        'shop.auth.UserThrottle',
        'shop.auth.ScopedThrottle',  # only views with throttle_scope
    ],
    # signup: per IP per day, against bulk accounts that hoard stock with free COD orders.
    # Mobile carriers put many people behind one IP (CGNAT), so this stays loose.
    # guest_order: orders without an account, per IP; loose for CGNAT, the per-phone cap is the real limit.
    'DEFAULT_THROTTLE_RATES': {'anon': '120/min', 'user': '300/min', 'auth': '5/min', 'signup': '50/day',
                               'guest_order': '30/hour', 'comment': '20/hour',
                               'comment_action': '120/hour', 'app_register': '60/hour',  # loose for CGNAT; unused apps are pruned after a day
                               'app_token': '60/min'},
    # Client IP comes from REMOTE_ADDR, so a forged X-Forwarded-For can't dodge throttles.
    # Set to the number of reverse proxies in front of Django when deployed behind one.
    'NUM_PROXIES': int(os.environ.get('DJANGO_NUM_PROXIES', '0')),
}

FREE_DELIVERY_MIN = 299  # taka; Cartup-style free delivery threshold
DELIVERY_FEE = 60
MAX_PENDING_ORDERS = 5  # per buyer and per phone number; COD orders cost nothing, so this stops stock hoarding
TOKEN_TTL_DAYS = 30  # API tokens die after this; logging in again issues a fresh one

# AI apps (the MCP server in mcp-server/) sign in over OAuth: the app opens /api/oauth/authorize/, the buyer
# allows it on the React /connect page, and the app gets tokens for the MCP server, which spends them here.
MCP_RESOURCE_URL = os.environ.get('MCP_RESOURCE_URL', 'http://127.0.0.1:8100/mcp')
OAUTH2_PROVIDER = {
    'SCOPES': {'shop': 'Browse the shop, use your cart and place orders as you'},
    'DEFAULT_SCOPES': ['shop'],
    # The buyer signs in once per app: hourly access tokens renew from a refresh token that never expires
    # (a new one on each use). It dies only on a password change or when the app's tokens are removed in admin.
    'ACCESS_TOKEN_EXPIRE_SECONDS': 60 * 60,
    'REFRESH_TOKEN_EXPIRE_SECONDS': None,
    'ROTATE_REFRESH_TOKEN': True,
    # A used-up refresh token coming back means it was copied: revoke its whole chain, thief's copy included.
    'REFRESH_TOKEN_REUSE_PROTECTION': True,
    'REFRESH_TOKEN_GRACE_PERIOD_SECONDS': 120,  # two refreshes racing must not sign the app out
    'PKCE_REQUIRED': True,
    'ALLOW_LOCALHOST_LOOPBACK': True,  # desktop apps take the reply on a random localhost port (RFC 8252)
    # AI apps register themselves (RFC 7591); /connect shows where the buyer is sent back to, against look-alikes.
    'DCR_ENABLED': True,
    'DCR_REGISTRATION_PERMISSION_CLASSES': ('oauth2_provider.dcr.AllowAllDCRPermission',),
    'RESOURCE_SERVER_TOKEN_RESOURCE_VALIDATOR': 'shop.auth.mcp_audience',
    # What /.well-known/oauth-authorization-server advertises. AI apps are public clients: no secret, PKCE instead.
    'OAUTH2_GRANT_TYPES_SUPPORTED': ['authorization_code', 'refresh_token'],
    'OAUTH2_TOKEN_ENDPOINT_AUTH_METHODS_SUPPORTED': ['none', 'client_secret_post', 'client_secret_basic'],
    # RFC 9700: no implicit or password grant, S256 PKCE only, tokens only in the header, stored hashed.
    'COMPLIANT_BCP_RFC9700_IMPLICIT_GRANT': True,
    'COMPLIANT_BCP_RFC9700_PASSWORD_GRANT': True,
    'COMPLIANT_BCP_RFC9700_PKCE_METHOD': True,
    'COMPLIANT_BCP_RFC9700_ACCESS_TOKEN_TRANSPORT': True,
    'COMPLIANT_BCP_RFC9700_TOKEN_STORAGE': True,
}
# Failed logins, then locked out for LOGIN_LOCKOUT_SECONDS (see shop.auth.login_fail_keys). Counted on
# the API and admin logins together (else the API is a password oracle for admin accounts): per username
# and IP, per username from anywhere, and per IP on the admin login. Mobile carriers share IPs, so the
# API login keeps only its per-minute IP throttle, not an IP lockout.
# Tradeoff: locking anyone out (staff too) takes failures from ~10 IPs, not one; in return a botnet gets
# LOGIN_MAX_FAILS_PER_ACCOUNT guesses per lockout window at a staff account.
LOGIN_MAX_FAILS = 5
LOGIN_MAX_FAILS_PER_ACCOUNT = 50
LOGIN_LOCKOUT_SECONDS = 15 * 60

ADMIN_PATH = os.environ.get('DJANGO_ADMIN_PATH', 'admin/')  # use a non-default path in production
# Admin "View site" link. In dev the shop runs on the Vite server, not on Django's port.
SITE_URL = os.environ.get('DJANGO_SITE_URL', 'http://localhost:5173/' if DEBUG else '/')
