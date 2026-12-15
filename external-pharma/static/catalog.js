const ui = Object.fromEntries(
  ['search', 'query', 'export', 'message', 'matched', 'manufacturers', 'discontinued', 'categories', 'results', 'prev', 'next']
    .map(id => [id, document.getElementById(id)]),
)
const numbers = new Intl.NumberFormat('en-IN')
const money = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2, minimumFractionDigits: 2 })
const pageSize = 30
let current
let activeQuery = ''

async function json(url, signal) {
  const response = await fetch(url, { signal })
  if (!response.ok) throw new Error(`Catalog request failed (${response.status}).`)
  return await response.json()
}

function textNode(tag, text) {
  const node = document.createElement(tag)
  node.textContent = String(text)
  return node
}

async function load(offset = 0) {
  current?.abort()
  const request = new AbortController()
  current = request
  ui.prev.disabled = ui.next.disabled = true
  const params = new URLSearchParams({ q: activeQuery })
  ui.export.href = `/api/export?${params}`
  ui.message.textContent = 'Loading catalog…'
  try {
    const [page, analytics] = await Promise.all([
      json(`/api/catalog?${params}&offset=${offset}`, request.signal),
      json(`/api/analytics?${params}`, request.signal),
    ])
    if (request !== current) return
    ui.results.replaceChildren(...page.items.map(item => {
      const row = document.createElement('tr')
      const composition = [item.composition_1, item.composition_2].filter(Boolean).join(' + ')
      const values = [item.name, composition || '—', item.manufacturer || '—', item.pack || '—',
        item.price_inr == null ? '—' : money.format(item.price_inr),
        item.discontinued === 1 ? 'Discontinued' : item.discontinued === 0 ? 'Listed' : 'Unspecified']
      row.append(...values.map(value => textNode('td', value)))
      return row
    }))
    for (const key of ['matched', 'manufacturers', 'discontinued']) ui[key].textContent = numbers.format(analytics.summary[key] ?? 0)
    ui.categories.replaceChildren(...analytics.categories.map(item => textNode('li', `${item.category || 'Unspecified'} · ${numbers.format(item.records)}`)))
    ui.message.textContent = page.items.length ? `Showing ${offset + 1}–${offset + page.items.length} of ${numbers.format(analytics.summary.matched)}` : 'No matching formulations.'
    ui.prev.disabled = offset === 0
    ui.next.disabled = page.next_offset == null
    ui.prev.onclick = () => load(Math.max(0, offset - pageSize))
    ui.next.onclick = () => load(page.next_offset)
  } catch (error) {
    if (request !== current || request.signal.aborted) return
    ui.message.textContent = error.message
    ui.results.replaceChildren()
    ui.categories.replaceChildren()
    for (const key of ['matched', 'manufacturers', 'discontinued']) ui[key].textContent = '—'
  }
}

ui.search.addEventListener('submit', event => {
  event.preventDefault()
  activeQuery = ui.query.value.trim()
  void load()
})
void load()
