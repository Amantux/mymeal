// Vitest setup: guarantee Web Storage globals for jsdom tests.
//
// Node >= 22 defines experimental `localStorage`/`sessionStorage` accessors on
// globalThis that resolve to `undefined` unless Node is started with
// --localstorage-file. Those accessors shadow the Storage the jsdom environment
// would otherwise provide (vitest copies globals by assignment, and Node's
// setter silently drops the value), so modules that touch `localStorage` at
// store-creation time — e.g. src/stores/ui.js reading the saved theme — crash
// every test that mounts them with
// "TypeError: Cannot read properties of undefined (reading 'getItem')".
//
// When a global is missing or resolves to undefined/null, replace it with a
// minimal in-memory Storage. When the environment already provides a working
// implementation, this is a no-op, so specs keep exercising the real thing.

function memoryStorage() {
  const map = new Map()
  return {
    get length() {
      return map.size
    },
    key(i) {
      return [...map.keys()][i] ?? null
    },
    getItem(k) {
      return map.has(String(k)) ? map.get(String(k)) : null
    },
    setItem(k, v) {
      map.set(String(k), String(v))
    },
    removeItem(k) {
      map.delete(String(k))
    },
    clear() {
      map.clear()
    },
  }
}

for (const name of ['localStorage', 'sessionStorage']) {
  let usable = false
  try {
    usable = globalThis[name] != null
  } catch {
    usable = false // accessor threw (e.g. opaque origin) — treat as missing
  }
  if (usable) continue
  try {
    Object.defineProperty(globalThis, name, {
      value: memoryStorage(),
      configurable: true,
      writable: true,
    })
  } catch {
    try {
      globalThis[name] = memoryStorage()
    } catch {
      // Non-configurable, non-writable accessor: leave it alone rather than
      // crash the whole suite in setup.
    }
  }
}