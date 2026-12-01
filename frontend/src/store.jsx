import { useEffect, useState } from 'react'
import { api } from './api'
import { Store } from './useStore'

// localStorage can throw (private mode, blocked storage): never let it break the page.
const read = (k, fallback) => {
  try { return JSON.parse(localStorage.getItem(k)) ?? fallback } catch { return fallback }
}
const write = (k, v) => {
  try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, JSON.stringify(v)) } catch { /* ignore */ }
}

// The cart, its prices and totals live on the server (session); this only holds the last response.
export function StoreProvider({ children }) {
  const [auth, setAuth] = useState(() => read('haat-auth', null)) // {token, username}
  const [cart, setCart] = useState(null)
  const [config, setConfig] = useState(null) // the shop's settings and every fixed word on its pages
  const [configError, setConfigError] = useState(null)
  const [notice, setNotice] = useState(null) // toast: {text, link, at}

  const token = auth?.token
  useEffect(() => { write('haat-auth', auth) }, [auth])
  useEffect(() => { api('/config/').then(setConfig).catch(setConfigError) }, [])
  // One cart per account: signed in, the cart calls carry the token; a login or logout loads that cart.
  useEffect(() => {
    cartApi('/cart/').then(take).catch(() => {})
  }, [token]) // eslint-disable-line react-hooks/exhaustive-deps -- cartApi and take only use token and setters
  useEffect(() => {
    if (!notice) return
    const t = setTimeout(() => setNotice(null), 3500)
    return () => clearTimeout(t)
  }, [notice])

  const say = (text, link) => setNotice({ text, link, at: Date.now() })
  // The server says when it changed the cart itself (sold out, less stock, quantity cap).
  const take = (c) => { setCart(c); if (c.notice) say(c.notice); return c }
  // A stale token: forget it, which loads this browser's guest cart.
  const cartApi = (path, opts) => api(path, { ...opts, token })
    .catch((err) => { if (err.status === 401) setAuth(null); throw err })
  // On a refused change, show the cart the server has now (e.g. a line removed in another tab).
  const call = (path, opts) => cartApi(path, opts).then(take)
    .catch((err) => { say(err.message); if (err.status !== 401) cartApi('/cart/').then(setCart).catch(() => {}) })

  const value = {
    auth, config, configError, cart, notice,
    count: cart?.count ?? 0,
    // Resolves true once the item is in the cart, false if the server refused it.
    add: (p, quantity = 1, options = {}) =>
      cartApi('/cart/', { method: 'POST', body: { product: p.id, quantity, options } })
        .then((c) => { setCart(c); say(c.notice, true); return true })
        .catch((err) => { say(err.message); return false }),
    // A line id is the product id plus its choices ("12?Size=M"), so it must be URL-encoded.
    setQty: (id, quantity) => call(`/cart/${encodeURIComponent(id)}/`, { method: 'PATCH', body: { quantity } }),
    remove: (id) => call(`/cart/${encodeURIComponent(id)}/`, { method: 'DELETE' }),
    reloadCart: () => call('/cart/'),
    login: setAuth,
    expire: () => setAuth(null), // stale token: forget it; the account cart is back when they log in
    logout: () => {
      // Revokes the token and empties this device's guest session; the account keeps its cart for next login.
      api('/auth/logout/', { method: 'POST', token }).catch(() => {}).finally(() => api('/cart/').then(take).catch(() => {}))
      setAuth(null)
    },
  }
  return <Store.Provider value={value}>{children}</Store.Provider>
}
