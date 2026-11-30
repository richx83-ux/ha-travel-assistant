import { useState, useEffect, useRef } from 'react'
import Button from './Button'
import Input from './Input'
import Badge from './Badge'
import ImageUpload from './ImageUpload'

function assetUrl(url) {
  if (!url) return ''
  if (url.startsWith('http://') || url.startsWith('https://')) return url
  const base = (window.TA_BASE || window.location.pathname.replace(/\/react.*$/, '') || '') || ''
  return base + (url.startsWith('/') ? url : '/' + url)
}

function todayISO() {
  const d = new Date()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${d.getFullYear()}-${m}-${day}`
}

export default function PlaceDetail({ place, onClose, onSaved, footer = null }) {
  const [editing, setEditing] = useState(false)
  const [editTab, setEditTab] = useState('info')
  const [lightbox, setLightbox] = useState(false)
  const [form, setForm] = useState({ ...place })
  const [saving, setSaving] = useState(false)
  const [loaded, setLoaded] = useState(false)
  const [fromUrlBusy, setFromUrlBusy] = useState(false)
  const [fromUrlMsg, setFromUrlMsg] = useState('')
  const [fromUrlImages, setFromUrlImages] = useState([])
  const fileRef = useRef(null)

  // Always load the full place by id so trip stops and lists show the same details
  useEffect(() => {
    const id = place.id || place.location_id
    if (!id) return
    const base = (window.TA_BASE || window.location.pathname.replace(/\/react.*$/, '') || '') || ''
    fetch(base + '/api/places/' + id)
      .then((r) => r.ok ? r.json() : null)
      .then((p) => {
        if (p) {
          setForm({ ...place, ...p, id: p.id, name: p.name || place.name, url: p.url || place.url || place.location_url || '' })
          setLoaded(true)
        }
      })
      .catch(() => {})
  }, [place.id, place.location_id])

  const photo = assetUrl(form.image_url || form.visit_photo_url || '')
  const visitPhoto = assetUrl(form.visit_photo_url || '')
  const icon = assetUrl(place.icon_url)
  const location = [place.city, place.county, place.region].filter(Boolean).join(', ')

  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))

  const uploadVisitPhoto = async (file) => {
    if (!file) return
    const base = (window.TA_BASE || window.location.pathname.replace(/\/react.*$/, '') || '') || ''
    const formData = new FormData()
    formData.append('file', file)
    try {
      const res = await fetch(base + '/api/places/' + (form.id || place.id) + '/image', {
        method: 'POST',
        body: formData,
      })
      const d = await res.json()
      if (!res.ok) throw new Error(d.detail || 'Upload failed')
      setForm((f) => ({ ...f, visit_photo_url: d.url || '' }))
    } catch (e) {
      alert(e.message || 'Upload failed')
    } finally {
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  const save = async () => {
    setSaving(true)
    const base = (window.TA_BASE || window.location.pathname.replace(/\/react.*$/, '') || '') || ''
    try {
      const res = await fetch(base + '/api/places/' + place.id, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: form.name,
          address: form.address,
          notes: form.notes,
          url: form.url,
          opening_hours: form.opening_hours,
          city: form.city,
          county: form.county,
          region: form.region,
          postcode: form.postcode,
          visit_duration_mins: form.visit_duration_mins,
          visited: !!form.visited,
          visit_date: form.visited ? (form.visit_date || null) : null,
          image_url: form.image_url || '',
          visit_photo_url: form.visit_photo_url || '',
          hidden: form.hidden ? 1 : 0,
        }),
      })
      if (!res.ok) throw new Error('Save failed')
      setEditing(false)
      onSaved && onSaved({ ...place, ...form, visited: !!form.visited, visit_date: form.visited ? (form.visit_date || null) : null })
      window.dispatchEvent(new Event('ta-data-changed'))
    } catch (e) {
      alert(e.message)
    } finally {
      setSaving(false)
    }
  }

  const remove = async () => {
    if (!confirm('Delete this place? This cannot be undone.')) return
    const base = (window.TA_BASE || window.location.pathname.replace(/\/react.*$/, '') || '') || ''
    const res = await fetch(base + '/api/places/' + place.id + '/delete', { method: 'POST' })
    if (!res.ok) { alert('Delete failed'); return }
    onSaved && onSaved({ ...place, _deleted: true })
    onClose()
  }

  const updateFromUrl = async () => {
    const id = form.id || place.id
    const url = (form.url || '').trim()
    if (!id) return
    if (!url) {
      setFromUrlMsg('Paste a website or Google link in Website first')
      return
    }
    setFromUrlBusy(true)
    setFromUrlMsg('')
    setFromUrlImages([])
    const base = (window.TA_BASE || window.location.pathname.replace(/\/react.*$/, '') || '') || ''
    try {
      const res = await fetch(base + '/api/places/' + id + '/from-url', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ url }),
      })
      const d = await res.json().catch(() => ({}))
      if (!res.ok) throw new Error(d.detail || `Update failed (${res.status})`)
      setForm((f) => ({
        ...f,
        name: d.name || f.name,
        postcode: d.postcode || f.postcode,
        city: d.city || f.city,
        address: d.address || f.address,
        notes: d.notes || f.notes,
        url: d.url || f.url,
      }))
      setFromUrlImages(d.images || [])
      setFromUrlMsg(
        (d.images || []).length
          ? 'Updated from link — choose a picture'
          : 'Updated from link (no pictures found)',
      )
      setEditTab((d.images || []).length ? 'images' : 'info')
      window.dispatchEvent(new Event('ta-data-changed'))
    } catch (e) {
      setFromUrlMsg(e.message || 'Could not read that link')
    } finally {
      setFromUrlBusy(false)
    }
  }

  const pickFromUrlImage = async (src) => {
    const id = form.id || place.id
    if (!id || !src) return
    const base = (window.TA_BASE || window.location.pathname.replace(/\/react.*$/, '') || '') || ''
    try {
      const res = await fetch(base + '/api/places/' + id, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ image_url: src }),
      })
      if (!res.ok) throw new Error('Could not save picture')
      setForm((f) => ({ ...f, image_url: src }))
      setFromUrlImages([])
      setFromUrlMsg('Picture saved')
      onSaved && onSaved({ ...place, ...form, image_url: src })
      window.dispatchEvent(new Event('ta-data-changed'))
    } catch (e) {
      setFromUrlMsg(e.message || 'Could not save picture')
    }
  }

  const cancel = () => {
    setForm({ ...place })
    setFromUrlImages([])
    setFromUrlMsg('')
    setEditing(false)
  }

  const toggleVisited = () => {
    const next = !form.visited
    setForm((f) => ({
      ...f,
      visited: next,
      visit_date: next ? (f.visit_date || todayISO()) : null,
    }))
  }

  return (
    <div className="fixed inset-0 z-50 flex items-end md:items-center justify-center p-0 md:p-4">
      <div className="absolute inset-0 bg-black/50" onClick={onClose} />
      <div className="relative w-full max-w-lg bg-white dark:bg-slate-900 rounded-t-2xl md:rounded-2xl shadow-xl max-h-[90vh] overflow-auto">
        {/* Header image */}
        <div className="relative h-32 bg-slate-200 dark:bg-slate-800">
          {photo ? (
            <img src={photo} alt="" className="w-full h-full object-cover" />
          ) : (
            <div className="w-full h-full flex items-center justify-center text-4xl text-slate-400" style={{ backgroundColor: place.primary_color || '#0d9488' }}>
              {(place.name || '?')[0]}
            </div>
          )}
          {icon && (
            <img src={icon} alt="" className="absolute bottom-3 left-3 w-10 h-10 rounded-full border-2 border-white bg-white object-contain" />
          )}
          <div className="absolute top-3 right-3 flex gap-2">
            {!editing && (
              <button onClick={() => setEditing(true)} className="w-8 h-8 rounded-full bg-black/40 text-white flex items-center justify-center" title="Edit" aria-label="Edit">
                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M15.232 5.232l3.536 3.536m-2.036-5.036a2.5 2.5 0 113.536 3.536L6.5 21.036H3v-3.572L16.732 3.732z" />
                </svg>
              </button>
            )}
            <button onClick={onClose} className="w-8 h-8 rounded-full bg-black/40 text-white flex items-center justify-center" aria-label="Close">&times;</button>
          </div>
        </div>

        <div className="p-3">
          <div className="flex items-start justify-between gap-2">
            {editing ? (
              <Input value={form.name || ''} onChange={(e) => set('name', e.target.value)} className="text-lg font-semibold" />
            ) : (
              <h2 className="text-xl font-semibold text-slate-900 dark:text-slate-100">{place.name}</h2>
            )}
            {form.visited && visitPhoto ? (
              <button type="button" onClick={() => setLightbox(true)} className="cursor-pointer">
                <Badge color="green">Visited</Badge>
              </button>
            ) : (
              <Badge color={form.visited ? 'green' : 'gray'}>
                {form.visited ? 'Visited' : 'Not visited'}
              </Badge>
            )}
          </div>
          {!editing && location && <p className="text-sm text-slate-500 mt-1">{location}</p>}
          {!editing && place.theme_name && <p className="text-xs text-slate-400">{place.theme_name}</p>}

          {/* Read-only visit details in view mode */}
          {!editing && form.visited && form.visit_date && (
            <div className="mt-2 text-sm text-slate-500">Visited on {form.visit_date}</div>
          )}

          {/* Cruise itinerary (shown for cruise ship type or when itinerary exists) */}
          {((form.category_type_name || '') + ' ' + (form.theme_name || '') + ' ' + (place.theme_name || '')).toLowerCase().includes('cruise') || form.itinerary_json ? (
            <CruiseItinerary placeId={form.id || place.id} base={(window.TA_BASE || window.location.pathname.replace(/\/react.*$/, '') || '') || ''} editing={editing} />
          ) : null}

          {editing ? (
            <div className="mt-3">
              <div className="flex gap-1 mb-3 border-b border-slate-200 dark:border-slate-700">
                {[
                  { id: 'info', label: 'Info' },
                  { id: 'address', label: 'Address' },
                  { id: 'visit', label: 'Visit' },
                  { id: 'images', label: 'Images' },
                ].map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setEditTab(tab.id)}
                    className={`px-3 py-1.5 text-sm font-medium border-b-2 -mb-px ${
                      editTab === tab.id
                        ? 'border-teal-600 text-teal-700 dark:text-teal-400'
                        : 'border-transparent text-slate-500 hover:text-slate-700'
                    }`}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>

              {editTab === 'info' && (
                <div className="space-y-2 text-sm">
                  <label className="flex items-center justify-between text-sm">
                    <span>Hide from places</span>
                    <button type="button" onClick={() => set('hidden', form.hidden ? 0 : 1)} className="flex items-center">
                      <span className={`relative w-10 h-6 rounded-full transition-colors ${form.hidden ? 'bg-brand-600' : 'bg-slate-300'}`}>
                        <span className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow transition-transform ${form.hidden ? 'translate-x-4' : ''}`} />
                      </span>
                    </button>
                  </label>
                  <Field label="Notes" editing={true} value={form.notes} onChange={(v) => set('notes', v)} multiline />
                  <Field label="Website" editing={true} value={form.url} onChange={(v) => set('url', v)} />
                  <div className="space-y-2 border border-slate-200 dark:border-slate-700 rounded-lg p-2">
                    <div className="text-xs font-medium text-slate-500">Update from URL</div>
                    <p className="text-xs text-slate-400">
                      Uses the Website link above (Google Maps or hotel site) to refresh notes, address and pictures.
                    </p>
                    <Button variant="secondary" type="button" onClick={updateFromUrl} disabled={fromUrlBusy || !(form.url || '').trim()}>
                      {fromUrlBusy ? 'Updating…' : 'Update from URL'}
                    </Button>
                    {fromUrlMsg && <p className="text-xs text-slate-500">{fromUrlMsg}</p>}
                  </div>
                  <div className="grid grid-cols-2 gap-1.5">
                    <Field label="Opening hours" editing={true} value={form.opening_hours} onChange={(v) => set('opening_hours', v)} />
                    <Field label="Visit duration (mins)" editing={true} value={form.visit_duration_mins} onChange={(v) => set('visit_duration_mins', v)} />
                  </div>
                </div>
              )}

              {editTab === 'address' && (
                <div className="space-y-2 text-sm">
                  <Field label="Address" editing={true} value={form.address} onChange={(v) => set('address', v)} />
                  <div className="grid grid-cols-2 gap-1.5">
                    <Field label="City" editing={true} value={form.city} onChange={(v) => set('city', v)} />
                    <Field label="County" editing={true} value={form.county} onChange={(v) => set('county', v)} />
                    <Field label="Region" editing={true} value={form.region} onChange={(v) => set('region', v)} />
                    <Field label="Postcode" editing={true} value={form.postcode} onChange={(v) => set('postcode', v)} />
                  </div>
                </div>
              )}

              {editTab === 'visit' && (
                <div className="space-y-3 text-sm">
                  <div className="flex items-center justify-between">
                    <span className="text-sm font-medium">Visited</span>
                    <button type="button" onClick={toggleVisited} className="flex items-center">
                      <span className={`relative w-10 h-6 rounded-full transition-colors ${form.visited ? 'bg-emerald-600' : 'bg-slate-300'}`}>
                        <span className={`absolute top-0.5 left-0.5 w-5 h-5 bg-white rounded-full shadow transition-transform ${form.visited ? 'translate-x-4' : ''}`} />
                      </span>
                    </button>
                  </div>
                  {form.visited && (
                    <>
                      <div>
                        <label className="text-xs font-medium text-slate-500">Visit date</label>
                        <input
                          type="date"
                          className="mt-1 w-full px-3 py-2 border border-slate-300 dark:border-slate-600 rounded-lg text-sm bg-white dark:bg-slate-800"
                          value={form.visit_date || ''}
                          onChange={(e) => set('visit_date', e.target.value || null)}
                        />
                      </div>
                      <div>
                        <div className="text-xs font-medium text-slate-500 mb-1">Visit picture</div>
                        {visitPhoto ? (
                          <img src={visitPhoto} alt="Visit" className="w-full max-h-40 object-cover rounded-lg border border-slate-200 dark:border-slate-700" />
                        ) : (
                          <div className="text-sm text-slate-500 py-1">No visit picture</div>
                        )}
                        <div className="flex gap-2 mt-2">
                          <input ref={fileRef} type="file" accept="image/*" className="hidden" onChange={(e) => uploadVisitPhoto(e.target.files?.[0])} />
                          <Button variant="secondary" type="button" onClick={() => fileRef.current?.click()}>
                            {visitPhoto ? 'Change picture' : 'Add picture'}
                          </Button>
                          {visitPhoto && (
                            <Button variant="secondary" type="button" onClick={() => set('visit_photo_url', '')}>
                              Remove picture
                            </Button>
                          )}
                        </div>
                      </div>
                    </>
                  )}
                </div>
              )}

              {editTab === 'images' && (
                <div className="text-sm space-y-3">
                  <ImageUpload
                    value={form.image_url || ''}
                    uploadUrl={((window.TA_BASE || window.location.pathname.replace(/\/react.*$/, '') || '') || '') + '/api/places/' + place.id + '/image'}
                    onUploaded={async (url) => {
                      setForm((f) => ({ ...f, image_url: url }))
                      if (!url) {
                        const base = (window.TA_BASE || window.location.pathname.replace(/\/react.*$/, '') || '') || ''
                        await fetch(base + '/api/places/' + place.id + '/clear-image', { method: 'POST' })
                      }
                    }}
                    label="Place image"
                  />
                  {fromUrlImages.length > 0 && (
                    <div className="space-y-2">
                      <div className="text-xs text-slate-500">Choose a picture from the link</div>
                      <div className="grid grid-cols-5 gap-2">
                        {fromUrlImages.map((src) => (
                          <button
                            key={src}
                            type="button"
                            onClick={() => pickFromUrlImage(src)}
                            className={`rounded overflow-hidden border-2 ${
                              form.image_url === src ? 'border-teal-600' : 'border-transparent hover:border-slate-300'
                            }`}
                          >
                            <img src={src} alt="" className="w-full h-14 object-cover" />
                          </button>
                        ))}
                      </div>
                      {fromUrlMsg && <p className="text-xs text-slate-500">{fromUrlMsg}</p>}
                    </div>
                  )}
                </div>
              )}
            </div>
          ) : (
            <div className="mt-3 space-y-2 text-sm">
              <Field label="Address" editing={false} value={form.address} onChange={(v) => set('address', v)} />
              <div className="grid grid-cols-2 gap-1.5">
                <Field label="City" editing={false} value={form.city} onChange={(v) => set('city', v)} />
                <Field label="County" editing={false} value={form.county} onChange={(v) => set('county', v)} />
                <Field label="Region" editing={false} value={form.region} onChange={(v) => set('region', v)} />
                <Field label="Postcode" editing={false} value={form.postcode} onChange={(v) => set('postcode', v)} />
              </div>
              <Field label="Notes" editing={false} value={form.notes} onChange={(v) => set('notes', v)} multiline />
              <Field label="Website" editing={false} value={form.url} onChange={(v) => set('url', v)} link={true} />
              <div className="grid grid-cols-2 gap-1.5">
                <Field label="Opening hours" editing={false} value={form.opening_hours} onChange={(v) => set('opening_hours', v)} />
                <Field label="Visit duration (mins)" editing={false} value={form.visit_duration_mins} onChange={(v) => set('visit_duration_mins', v)} />
              </div>
            </div>
          )}

          <div className="flex justify-between gap-2 mt-4">
            {editing ? (
              <>
                <Button variant="secondary" onClick={remove}>Delete</Button>
                <div className="flex gap-2">
                  <Button variant="secondary" onClick={cancel} disabled={saving}>Cancel</Button>
                  <Button onClick={save} disabled={saving}>{saving ? 'Saving…' : 'Save'}</Button>
                </div>
              </>
            ) : null}
          </div>
          {!editing && footer}
        </div>
      </div>

      {lightbox && visitPhoto && (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/80 p-4" onClick={() => setLightbox(false)}>
          <div className="relative max-w-full max-h-full" onClick={(e) => e.stopPropagation()}>
            <img src={visitPhoto} alt="Visit" className="max-w-full max-h-[85vh] object-contain rounded-lg" />
            <button
              onClick={() => setLightbox(false)}
              className="absolute top-2 right-2 w-9 h-9 rounded-full bg-black/60 text-white text-xl flex items-center justify-center shadow-lg hover:bg-black/80"
              aria-label="Close"
            >
              &times;
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

function Field({ label, editing, value, onChange, multiline, link }) {
  // Hide empty/false/0 values in view mode to reduce clutter
  const display = value === 0 || value === false || value == null || value === '' ? '' : String(value)
  if (!editing && !display && !link) return null
  return (
    <div>
      <div className="text-xs font-medium text-slate-500 mb-0.5">{label}</div>
      {editing ? (
        multiline ? (
          <textarea
            className="w-full px-3 py-1.5 border border-slate-300 dark:border-slate-600 rounded-lg text-sm bg-white dark:bg-slate-800"
            rows={2}
            value={value || ''}
            onChange={(e) => onChange(e.target.value)}
          />
        ) : (
          <Input value={value || ''} onChange={(e) => onChange(e.target.value)} />
        )
      ) : link && value ? (
        <a href={value} target="_blank" rel="noopener" className="text-brand-600 hover:underline break-all text-xs">{value}</a>
      ) : (
        <div className="text-slate-800 dark:text-slate-200 whitespace-pre-wrap text-sm">{display || '—'}</div>
      )}
    </div>
  )
}


function gbDate(iso) {
  if (!iso) return ''
  const [y, m, d] = String(iso).slice(0, 10).split('-')
  return d && m && y ? d + '-' + m + '-' + y : iso
}

function CruiseItinerary({ placeId, base, editing }) {
  const [cruises, setCruises] = useState([])
  const [openId, setOpenId] = useState(null)
  const [days, setDays] = useState({})
  const [url, setUrl] = useState('')
  const [startDate, setStartDate] = useState('')
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')

  const load = () => {
    fetch(base + '/api/ships/' + placeId + '/cruises')
      .then(r => r.json())
      .then(d => setCruises(d.cruises || []))
      .catch(() => {})
  }
  useEffect(() => { if (placeId) load() }, [placeId])

  const toggle = async (id) => {
    if (openId === id) { setOpenId(null); return }
    setOpenId(id)
    if (!days[id]) {
      const r = await fetch(base + '/api/cruises/' + id)
      const d = await r.json()
      setDays(prev => ({ ...prev, [id]: d.days || [] }))
    }
  }

  const doImport = async () => {
    if (!url.trim()) return
    setBusy(true); setMsg('')
    const res = await fetch(base + '/api/ships/' + placeId + '/cruises/import', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ url, start_date: startDate || undefined })
    })
    const d = await res.json()
    setBusy(false)
    if (d.ok) { setMsg('Added ' + d.name); setUrl(''); load() }
    else setMsg(d.detail || 'Import failed')
  }

  return (
    <div className="mt-3 p-3 rounded-lg bg-slate-50 dark:bg-slate-800/60 border border-slate-200 dark:border-slate-700 space-y-2">
      <div className="text-sm font-medium">Cruises</div>
      {cruises.length === 0 && <div className="text-sm text-slate-500">No sailings yet. Import a cruise URL.</div>}
      {cruises.map((cr) => (
        <div key={cr.id} className="border border-slate-200 dark:border-slate-700 rounded-lg">
          <button type="button" className="w-full flex items-center justify-between px-3 py-2 text-sm" onClick={() => toggle(cr.id)}>
            <span className="font-medium">{cr.name || (cr.code + '-' + cr.year)}</span>
            <span className="text-xs text-slate-400">{cr.start_date || ''} {openId === cr.id ? '▾' : '▸'}</span>
          </button>
          {openId === cr.id && (
            <div className="px-3 pb-2 space-y-1">
              {(days[cr.id] || []).map((d) => (
                <div key={d.id || d.day} className="flex items-center gap-2 text-sm">
                  {d.image_url && <img src={d.image_url} alt="" className="w-8 h-8 rounded object-cover" />}
                  <span className="text-xs text-slate-400 w-12">Day {d.day}</span>
                  <span className="text-xs text-slate-400 w-20">{gbDate(d.date)}</span>
                  <span className="flex-1 truncate">{d.port}</span>
                </div>
              ))}
              {(days[cr.id] || []).length === 0 && <div className="text-xs text-slate-500">No ports.</div>}
            </div>
          )}
        </div>
      ))}
      <div className="pt-2 space-y-2">
        <input className="w-full px-2 py-1 border rounded text-sm bg-white dark:bg-slate-800" placeholder="Paste cruise URL (SeaScanner or P&O)" value={url} onChange={e => setUrl(e.target.value)} />
        <input type="date" className="w-full px-2 py-1 border rounded text-sm bg-white dark:bg-slate-800" value={startDate} onChange={e => setStartDate(e.target.value)} title="Departure date if the page does not show one" />
        <Button variant="secondary" type="button" onClick={doImport} disabled={busy || !url.trim()}>{busy ? 'Importing…' : 'Import sailing'}</Button>
        {msg && <div className="text-xs text-slate-500">{msg}</div>}
      </div>
    </div>
  )
}
