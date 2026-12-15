const ui = Object.fromEntries(
  ['search', 'query', 'export', 'dispatchAll', 'podState', 'podName', 'podMem', 'mqName', 'mqState', 'mqSent', 'podReqs',
    'message', 'matched', 'manufacturers', 'discontinued', 'categories', 'results', 'prev', 'next']
    .map(id => [id, document.getElementById(id)]),
)
const numbers = new Intl.NumberFormat('en-IN')
const money = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2, minimumFractionDigits: 2 })
const pageSize = 30
let current
let activeQuery = ''
let currentItems = []
let wasDown = false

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

async function refreshPodStatus() {
  try {
    const res = await fetch('/api/pod-status', { cache: 'no-store' })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    ui.podName.textContent = `Pod: ${data.pod}`
    const limitLabel = data.limit_mb ? `${data.limit_mb} MiB` : 'unlimited'
    const pctLabel = data.memory_pct == null ? '' : ` (${data.memory_pct}%)`
    ui.podMem.textContent = `${data.memory_mb} / ${limitLabel}${pctLabel}`
    ui.mqName.textContent = data.mq_qmgr || 'QM1'
    ui.mqState.textContent = data.mq_connected ? 'Connected' : 'Connecting'
    ui.mqSent.textContent = numbers.format(data.mq_sent || 0)
    ui.podReqs.textContent = numbers.format(data.requests)

    if (data.memory_pct != null && data.memory_pct >= 80) {
      ui.podState.className = 'pod-pill pod-warn'
      ui.podState.textContent = `HIGH MEMORY (${data.memory_pct}%)`
    } else {
      ui.podState.className = 'pod-pill pod-ok'
      ui.podState.textContent = 'HEALTHY'
      if (wasDown) {
        wasDown = false
        ui.message.textContent = `Recovered on pod ${data.pod} (memory limit: ${limitLabel}).`
        void load()
      }
    }
  } catch {
    wasDown = true
    ui.podState.className = 'pod-pill pod-down'
    ui.podState.textContent = 'POD RECOVERING'
    ui.podName.textContent = 'Pod restarting — waiting for Autoheal Kubernetes recovery…'
  }
}

async function dispatchBatch(item, btn) {
  btn.disabled = true
  btn.textContent = 'Sending…'
  try {
    const res = await fetch('/api/dispatch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        medicine_id: item.id ?? null,
        medicine_name: item.name,
        manufacturer: item.manufacturer || '',
        units: 25,
      }),
    })
    const body = await res.json()
    ui.message.textContent = body.queued
      ? `Dispatched ${item.name} batch to IBM MQ (${body.queue}).`
      : `Recorded ${item.name} order (IBM MQ ${body.queue} syncing).`
    btn.textContent = 'Queued ✓'
    void refreshPodStatus()
  } catch (err) {
    ui.message.textContent = `Dispatch error: ${err.message}`
    btn.textContent = 'Dispatch MQ'
  } finally {
    setTimeout(() => {
      btn.disabled = false
      btn.textContent = 'Dispatch MQ'
    }, 1500)
  }
}

async function load(offset = 0) {
  current?.abort()
  const request = new AbortController()
  current = request
  ui.prev.disabled = ui.next.disabled = true
  const params = new URLSearchParams({ q: activeQuery })
  ui.message.textContent = 'Loading catalog…'
  try {
    const [page, analytics] = await Promise.all([
      json(`/api/catalog?${params}&offset=${offset}`, request.signal),
      json(`/api/analytics?${params}`, request.signal),
    ])
    if (request !== current) return
    currentItems = page.items || []
    ui.results.replaceChildren(...currentItems.map(item => {
      const row = document.createElement('tr')
      const composition = [item.composition_1, item.composition_2].filter(Boolean).join(' + ')
      const values = [item.name, composition || '—', item.manufacturer || '—', item.pack || '—',
        item.price_inr == null ? '—' : money.format(item.price_inr),
        item.discontinued === 1 ? 'Discontinued' : item.discontinued === 0 ? 'Listed' : 'Unspecified']
      row.append(...values.map(value => textNode('td', value)))
      const actionCell = document.createElement('td')
      const btn = document.createElement('button')
      btn.type = 'button'
      btn.className = 'btn-dispatch'
      btn.textContent = 'Dispatch MQ'
      btn.onclick = () => void dispatchBatch(item, btn)
      actionCell.appendChild(btn)
      row.appendChild(actionCell)
      return row
    }))
    for (const key of ['matched', 'manufacturers', 'discontinued']) ui[key].textContent = numbers.format(analytics.summary[key] ?? 0)
    ui.categories.replaceChildren(...analytics.categories.map(item => textNode('li', `${item.category || 'Unspecified'} · ${numbers.format(item.records)}`)))
    ui.message.textContent = currentItems.length ? `Showing ${offset + 1}–${offset + currentItems.length} of ${numbers.format(analytics.summary.matched)}` : 'No matching formulations.'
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

async function runExport() {
  ui.export.disabled = true
  ui.export.textContent = 'Exporting…'
  ui.message.textContent = 'Exporting full 253,973-record catalog JSON (watching pod memory telemetry)…'
  try {
    const res = await fetch('/api/export')
    if (!res.ok) throw new Error(`Export returned HTTP ${res.status}`)
    const blob = await res.blob()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'pharma-catalog.json'
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
    ui.message.textContent = 'Catalog export completed cleanly.'
  } catch (err) {
    ui.message.textContent = `Export interrupted (${err.message}) — pod recovering via Autoheal…`
    void refreshPodStatus()
  } finally {
    ui.export.disabled = false
    ui.export.textContent = 'Export JSON'
  }
}

async function dispatchPage() {
  if (!currentItems.length) return
  ui.dispatchAll.disabled = true
  ui.dispatchAll.textContent = `Dispatching ${currentItems.length}…`
  ui.message.textContent = `Publishing ${currentItems.length} formulation orders concurrently to IBM MQ DEV.QUEUE.1…`
  try {
    await Promise.allSettled(currentItems.map(item => fetch('/api/dispatch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        medicine_id: item.id ?? null,
        medicine_name: item.name,
        manufacturer: item.manufacturer || '',
        units: 50,
      }),
    })))
    ui.message.textContent = `Batch of ${currentItems.length} orders queued to IBM MQ (DEV.QUEUE.1).`
    void refreshPodStatus()
  } finally {
    ui.dispatchAll.disabled = false
    ui.dispatchAll.textContent = 'Dispatch page (MQ)'
  }
}

ui.search.addEventListener('submit', event => {
  event.preventDefault()
  activeQuery = ui.query.value.trim()
  void load()
})
ui.export.addEventListener('click', () => { void runExport() })
ui.dispatchAll.addEventListener('click', () => { void dispatchPage() })
void load()
void refreshPodStatus()
setInterval(() => { void refreshPodStatus() }, 1500)
