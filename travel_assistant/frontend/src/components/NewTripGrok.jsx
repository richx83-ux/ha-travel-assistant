import { useEffect, useMemo, useRef, useState } from 'react'
import Button from './Button'
import Input from './Input'
import PlaceCard from './PlaceCard'
import Badge from './Badge'
import GrokNearbyMap from './GrokNearbyMap'
import GrokRouteReview from './GrokRouteReview'

export default function NewTripGrok({ base = '', onClose, onCreated }) {
  const [configured, setConfigured] = useState(null)
  const [text, setText] = useState('im going to Normanton Park Hotel on 15th January and would like to visit english heritage sites nearby please on the 16th and 17th')
  const [plan, setPlan] = useState(null)
  const [nearbyMap, setNearbyMap] = useState(null)
  const [step, setStep] = useState('pick') // pick | route
  const [routeDays, setRouteDays] = useState([])
  const [home, setHome] = useState(null)
  const [startPlaceId, setStartPlaceId] = useState('')
  const [finishPlaceId, setFinishPlaceId] = useState('')
  const [categories, setCategories] = useState([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const textRef = useRef(null)

  useEffect(() => {
    fetch(base + '/api/grok/status')
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((d) => setConfigured(!!d.configured))
      .catch(() => setConfigured(null))
    fetch(base + '/api/settings')
      .then((r) => (r.ok ? r.json() : Promise.reject()))
      .then((d) => {
        const h = d.home || null
        if (h) {
          const normalised = {
            ...h,
            id: h.id,
            location_id: h.id,
            name: h.name || h.location_name || 'Home',
            is_home: true,
            theme_name: h.theme_name || 'Home',
          }
          setHome(normalised)
          setStartPlaceId((prev) => prev || String(h.id))
          setFinishPlaceId((prev) => prev || String(h.id))
        }
      })
      .catch(() => {})
  }, [base])

  useEffect(() => {
    if (!plan) {
      // Let the modal paint, then focus so the box is ready to type into
      const t = setTimeout(() => textRef.current?.focus(), 50)
      return () => clearTimeout(t)
    }
  }, [plan])

  const setTrip = (field, value) => {
    setPlan((p) => ({ ...p, trip: { ...p.trip, [field]: value } }))
  }

  const applyMatch = (place, matched) => {
    if (!matched) {
      return { ...place, location_id: null, matched_place: null }
    }
    return {
      ...place,
      location_id: matched.id,
      matched_place: matched,
      category: matched.theme_name || place.category,
      city: place.city || matched.city || '',
      postcode: place.postcode || matched.postcode || '',
    }
  }

  const patchPlace = (index, patch) => {
    setPlan((p) => {
      if (!p) return p
      const places = p.places.map((place, i) => (i === index ? { ...place, ...patch } : place))
      return { ...p, places }
    })
  }

  const lookupNewHotel = async (index, place) => {
    if (!place?.is_accommodation || place.matched_place || !(place.name || '').trim()) return
    patchPlace(index, { lookup_busy: true, lookup_error: '' })
    try {
      const r = await fetch(base + '/api/command/lookup-place', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: place.name,
          city: place.city || '',
          postcode: place.postcode || '',
          url: place.url || '',
        }),
      })
      const d = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(d.detail || `Lookup failed (${r.status})`)
      patchPlace(index, {
        lookup_busy: false,
        lookup_done: true,
        lookup_images: d.images || [],
        url: d.url || place.url || '',
        notes: place.notes || d.notes || '',
        city: place.city || d.city || '',
        postcode: place.postcode || d.postcode || '',
        // Keep any picture the user already picked; otherwise wait for a click
        image_url: place.image_url || '',
      })
    } catch (e) {
      patchPlace(index, {
        lookup_busy: false,
        lookup_done: true,
        lookup_images: place.lookup_images || [],
        lookup_error: e.message || 'Could not look up that hotel',
      })
    }
  }

  // Unmatched hotels: look up website/pictures like Add from link, then ask the user to pick
  useEffect(() => {
    if (!plan || step !== 'pick') return
    plan.places.forEach((place, index) => {
      if (
        place.is_accommodation
        && !place.matched_place
        && (place.name || '').trim()
        && !place.lookup_done
        && !place.lookup_busy
      ) {
        lookupNewHotel(index, place)
      }
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [plan, step, base])

  const rematchPlace = async (index, name) => {
    try {
      const r = await fetch(base + '/api/command/match-places', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }),
      })
      const d = await r.json().catch(() => ({}))
      const matched = d.matches?.[0]?.matched_place || null
      let nextPlace = null
      setPlan((p) => {
        const places = p.places.map((place, i) => {
          if (i !== index) return place
          nextPlace = applyMatch({
            ...place,
            name,
            lookup_images: [],
            lookup_done: false,
            lookup_busy: false,
            image_url: matched ? (matched.image_url || '') : '',
            url: matched ? (place.url || '') : '',
          }, matched)
          return nextPlace
        })
        return { ...p, places }
      })
      // useEffect will start lookup for unmatched hotels once lookup_done is false
    } catch (e) {
      // Leave the current match state alone if lookup fails
    }
  }

  const setPlace = (index, field, value) => {
    setPlan((p) => {
      const places = p.places.map((place, i) => {
        if (i !== index) return place
        const next = { ...place, [field]: value }
        if (field === 'name') {
          // Clear stale match until blur rematch runs (lookup resets there too)
          next.location_id = null
          next.matched_place = null
        }
        if (field === 'is_accommodation') {
          const hotelCat = categories.find((c) => /hotel|accommodation/i.test(c.name || ''))
          const activities = categories.find((c) => (c.name || '').toLowerCase() === 'activities')
          if (value) {
            next.category = hotelCat?.name || next.category || 'Hotels'
            next.lookup_done = false
            next.lookup_busy = false
          } else if (!next.category || /hotel|accommodation/i.test(next.category)) {
            next.category = activities?.name || 'Activities'
          }
        }
        return next
      })
      return { ...p, places }
    })
  }

  const removePlace = (index) => {
    setPlan((p) => ({ ...p, places: p.places.filter((_, i) => i !== index) }))
  }

  const planWithGrok = async () => {
    if (!text.trim()) {
      setError('Describe where you are going, when, and where you are staying.')
      return
    }
    setError('')
    setBusy(true)
    try {
      const r = await fetch(base + '/api/command', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: text.trim() }),
      })
      const d = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(d.detail || `Could not plan (${r.status})`)
      const cats = d.categories || []
      setCategories(cats)
      const activities = cats.find((c) => (c.name || '').toLowerCase() === 'activities')?.name || 'Activities'
      const hotelCat = cats.find((c) => /hotel|accommodation/i.test(c.name || ''))?.name || 'Hotels'
      const nameLooksHotel = (name) => /\b(hotel|motel|inn|guesthouse|guest house|b&b|bed and breakfast)\b/i.test(name || '')
      const places = (d.plan?.places || []).map((p) => {
        const name = p.name || ''
        const isHotel = !!p.is_accommodation || nameLooksHotel(name)
        let category = (p.category || '').trim()
        if (isHotel) category = hotelCat
        else if (!category) category = activities
        else if (/hotel|accommodation/i.test(category)) category = activities
        // Don't trust a matched cruise-ship card for a hotel name
        let matched = p.matched_place || null
        if (isHotel && matched && /cruise/i.test(`${matched.theme_name || ''} ${matched.category_type_name || ''}`)) {
          matched = null
        }
        const dayNumber = Math.max(1, Number(p.day_number) || 1)
        const dayNumbers = Array.isArray(p.day_numbers) && p.day_numbers.length
          ? [...new Set(p.day_numbers.map((d) => Math.max(1, Number(d) || 1)))].sort((a, b) => a - b)
          : [dayNumber]
        return {
          name,
          postcode: p.postcode || '',
          city: p.city || '',
          category: isHotel ? hotelCat : (matched?.theme_name || category),
          is_accommodation: isHotel,
          day_number: dayNumbers[0],
          day_numbers: dayNumbers,
          notes: p.notes || '',
          url: p.url || '',
          image_url: matched?.image_url || p.image_url || '',
          miles_from_hotel: p.miles_from_hotel,
          location_id: matched?.id || (matched ? p.location_id : null) || null,
          matched_place: matched,
          lookup_images: [],
          lookup_busy: false,
          lookup_done: false,
        }
      })
      setPlan({
        trip: {
          name: d.plan?.trip?.name || 'New trip',
          start_date: d.plan?.trip?.start_date || '',
          end_date: d.plan?.trip?.end_date || '',
          notes: d.plan?.trip?.notes || '',
        },
        places,
      })
      setNearbyMap(d.nearby_map || null)
    } catch (e) {
      setError(e.message || 'Could not plan that trip.')
    }
    setBusy(false)
  }

  const dayByPlaceId = useMemo(() => {
    const map = {}
    for (const p of plan?.places || []) {
      if (p.location_id != null && !p.is_accommodation) map[p.location_id] = p.day_number
    }
    return map
  }, [plan])

  const addSiteToDay = (site, day) => {
    setPlan((p) => {
      if (!p) return p
      const id = site.id
      const existing = p.places.findIndex((x) => x.location_id === id && !x.is_accommodation)
      const row = {
        name: site.name || '',
        postcode: site.postcode || '',
        city: site.city || '',
        category: site.theme_name || 'English Heritage',
        is_accommodation: false,
        day_number: day,
        day_numbers: [day],
        notes: site.miles_from_hotel != null ? `${site.miles_from_hotel} miles from hotel` : '',
        miles_from_hotel: site.miles_from_hotel,
        location_id: id,
        matched_place: site,
        latitude: site.latitude,
        longitude: site.longitude,
      }
      const places = [...p.places]
      if (existing >= 0) places[existing] = { ...places[existing], ...row }
      else places.push(row)
      return { ...p, places }
    })
  }

  const removeSite = (site) => {
    setPlan((p) => {
      if (!p) return p
      return {
        ...p,
        places: p.places.filter((x) => !(x.location_id === site.id && !x.is_accommodation)),
      }
    })
  }

  const hotelForRoute = useMemo(() => {
    const fromPlan = (plan?.places || []).find((p) => p.is_accommodation)
    if (fromPlan) {
      return {
        id: fromPlan.location_id || fromPlan.matched_place?.id,
        location_id: fromPlan.location_id || fromPlan.matched_place?.id,
        name: fromPlan.name,
        latitude: fromPlan.latitude ?? fromPlan.matched_place?.latitude ?? nearbyMap?.hotel?.latitude,
        longitude: fromPlan.longitude ?? fromPlan.matched_place?.longitude ?? nearbyMap?.hotel?.longitude,
        is_accommodation: true,
        theme_name: fromPlan.matched_place?.theme_name || fromPlan.category || 'Hotels',
      }
    }
    return nearbyMap?.hotel || null
  }, [plan, nearbyMap])

  const anchorChoices = useMemo(() => {
    const list = []
    const seen = new Set()
    const push = (p) => {
      if (!p?.id && !p?.location_id) return
      const id = String(p.id || p.location_id)
      if (seen.has(id)) return
      seen.add(id)
      list.push({
        id,
        name: p.name || p.location_name || 'Place',
        city: p.city || '',
        latitude: p.latitude ?? p.matched_place?.latitude,
        longitude: p.longitude ?? p.matched_place?.longitude,
        is_home: !!p.is_home,
        is_accommodation: !!p.is_accommodation,
        theme_name: p.theme_name || p.matched_place?.theme_name || p.category,
        icon_url: p.icon_url || p.matched_place?.icon_url,
        primary_color: p.primary_color || p.matched_place?.primary_color,
      })
    }
    if (home) push(home)
    if (hotelForRoute) push(hotelForRoute)
    for (const p of plan?.places || []) {
      if (p.is_accommodation && (p.location_id || p.matched_place?.id)) {
        push({
          id: p.location_id || p.matched_place.id,
          name: p.name,
          city: p.city,
          latitude: p.latitude ?? p.matched_place?.latitude,
          longitude: p.longitude ?? p.matched_place?.longitude,
          is_accommodation: true,
          theme_name: p.matched_place?.theme_name || p.category,
          icon_url: p.matched_place?.icon_url,
          primary_color: p.matched_place?.primary_color,
        })
      }
    }
    return list
  }, [home, hotelForRoute, plan])

  const placeByAnchorId = (id) => {
    if (!id) return null
    return anchorChoices.find((p) => String(p.id) === String(id)) || null
  }

  const startPlace = placeByAnchorId(startPlaceId) || home
  const finishPlace = placeByAnchorId(finishPlaceId) || home

  const tripTotalDays = useMemo(() => {
    const s = plan?.trip?.start_date
    const e = plan?.trip?.end_date
    if (s && e) {
      try {
        const a = new Date(s.slice(0, 10) + 'T12:00:00')
        const b = new Date(e.slice(0, 10) + 'T12:00:00')
        const n = Math.round((b - a) / 86400000) + 1
        if (n >= 1) return n
      } catch (_) { /* fall through */ }
    }
    const days = (plan?.places || []).map((p) => Number(p.day_number) || 1)
    return days.length ? Math.max(...days) : 1
  }, [plan])

  const buildDaysPayload = () => {
    const visits = (plan?.places || []).filter((p) => !p.is_accommodation)
    const byDay = {}
    for (const p of visits) {
      const day = Math.max(1, Number(p.day_number) || 1)
      if (!byDay[day]) byDay[day] = []
      byDay[day].push({
        ...p,
        latitude: p.latitude ?? p.matched_place?.latitude,
        longitude: p.longitude ?? p.matched_place?.longitude,
      })
    }
    return Object.keys(byDay)
      .map(Number)
      .sort((a, b) => a - b)
      .map((day) => ({ day, places: byDay[day] }))
  }

  const planRoute = async () => {
    if (!plan) return
    if (!(plan.trip?.name || '').trim()) {
      setError('Give the trip a name.')
      return
    }
    const pendingHotel = (plan.places || []).find(
      (p) => p.is_accommodation && !p.matched_place && p.lookup_busy,
    )
    if (pendingHotel) {
      setError('Still looking up hotel pictures — wait a moment, then try again.')
      return
    }
    const needsPicture = (plan.places || []).find(
      (p) => p.is_accommodation && !p.matched_place && (p.lookup_images || []).length > 0 && !p.image_url,
    )
    if (needsPicture) {
      setError(`Choose a picture for ${needsPicture.name || 'the hotel'} before continuing.`)
      return
    }
    const days = buildDaysPayload()
    if (!days.length) {
      setError('Add at least one place from the map before creating the trip.')
      return
    }
    if (!hotelForRoute?.latitude || !hotelForRoute?.longitude) {
      setError('Hotel location is missing — cannot plan a route yet.')
      return
    }
    if (!startPlace?.latitude || !startPlace?.longitude) {
      setError('Set a day 1 start location (defaults to Home).')
      return
    }
    if (!finishPlace?.latitude || !finishPlace?.longitude) {
      setError('Set a last-day finish location (defaults to Home).')
      return
    }
    setError('')
    setBusy(true)
    try {
      const r = await fetch(base + '/api/command/order-days', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          hotel: hotelForRoute,
          start: startPlace,
          finish: finishPlace,
          total_days: tripTotalDays,
          start_date: plan.trip?.start_date,
          end_date: plan.trip?.end_date,
          days,
        }),
      })
      const d = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(d.detail || `Could not order days (${r.status})`)
      setRouteDays(d.days || days)
      setStep('route')
    } catch (e) {
      setError(e.message || 'Could not plan the route.')
    }
    setBusy(false)
  }

  const createTrip = async () => {
    if (!plan) return
    setError('')
    setBusy(true)
    try {
      const hotels = (plan.places || []).filter((p) => p.is_accommodation)
      const orderedVisits = []
      for (const block of routeDays) {
        for (const p of block.places || []) {
          orderedVisits.push({
            ...p,
            day_number: block.day,
            day_numbers: [block.day],
            is_accommodation: false,
          })
        }
      }
      const finalPlan = {
        ...plan,
        trip: {
          ...plan.trip,
          start_place_id: startPlace?.id || startPlaceId || null,
          finish_place_id: finishPlace?.id || finishPlaceId || null,
        },
        places: [...hotels, ...orderedVisits],
      }
      const r = await fetch(base + '/api/command/apply', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ plan: finalPlan }),
      })
      const d = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(d.detail || `Could not create trip (${r.status})`)
      onCreated?.(d.trip_id, d)
    } catch (e) {
      setError(e.message || 'Could not create the trip.')
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-end sm:items-center justify-center bg-black/40 p-0 sm:p-4">
      <div className="bg-white dark:bg-slate-900 w-full sm:max-w-3xl sm:rounded-xl shadow-xl max-h-[92vh] flex flex-col">
        <div className="flex items-center justify-between px-4 py-3 border-b border-slate-200 dark:border-slate-700">
          <h2 className="text-lg font-semibold">New trip with Grok</h2>
          <button onClick={onClose} className="text-slate-500 text-sm px-2 py-1" disabled={busy}>Close</button>
        </div>

        <div className="overflow-y-auto p-4 space-y-4 flex-1">
          {configured === false && (
            <p className="text-sm text-amber-600">
              Add an xAI API key in Settings → xAI API key (or the add-on configuration) before planning with Grok.
            </p>
          )}

          {!plan && (
            <div className="space-y-3">
              <p className="text-sm text-slate-500">
                Describe where you are going, when, where you are staying, and any places you want to visit.
              </p>
              <textarea
                ref={textRef}
                className="w-full min-h-[160px] px-3 py-2 border border-slate-300 dark:border-slate-600 rounded-lg text-sm bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100"
                placeholder="Type your trip details here…"
                value={text}
                onChange={(e) => setText(e.target.value)}
                disabled={busy}
                autoFocus
              />
              <p className="text-xs text-slate-400">
                Example: Weekend in York, 14–16 March. Staying at The Grand York. Visit York Minster and the National Railway Museum.
              </p>
            </div>
          )}

          {plan && step === 'route' && (
            <div className="space-y-4">
              <div>
                <h3 className="text-sm font-semibold">Review driving order</h3>
                <p className="text-xs text-slate-500 mt-1">
                  Day 1 starts from {startPlace?.name || 'home'}; the last day finishes at {finishPlace?.name || 'home'} (not the hotel). Reorder stops if needed, then create the trip.
                </p>
              </div>
              <GrokRouteReview
                hotel={hotelForRoute}
                startPlace={startPlace}
                finishPlace={finishPlace}
                totalDays={tripTotalDays}
                days={routeDays}
                onChangeDays={(nextDays) => {
                  setRouteDays(nextDays)
                  // Keep draft places in sync when stops are removed on the route step
                  const keepIds = new Set()
                  const keepKeys = new Set()
                  for (const d of nextDays) {
                    for (const place of d.places || []) {
                      if (place.location_id != null) keepIds.add(String(place.location_id))
                      else keepKeys.add((place.name || '') + '|' + (place.day_number || d.day))
                    }
                  }
                  setPlan((p) => {
                    if (!p) return p
                    return {
                      ...p,
                      places: p.places.filter((x) => {
                        if (x.is_accommodation) return true
                        if (x.location_id != null) return keepIds.has(String(x.location_id))
                        return keepKeys.has((x.name || '') + '|' + (x.day_number || 1))
                      }),
                    }
                  })
                }}
              />
              <button
                type="button"
                className="text-sm text-slate-500 underline"
                onClick={() => { setStep('pick'); setError('') }}
                disabled={busy}
              >
                Back to places
              </button>
            </div>
          )}

          {plan && step === 'pick' && (
            <div className="space-y-4">
              <div className="bg-teal-50 dark:bg-teal-950/40 border border-teal-200 dark:border-teal-800 rounded-xl p-3 space-y-2">
                <h3 className="text-sm font-semibold text-teal-900 dark:text-teal-100">Confirm start & finish</h3>
                <p className="text-xs text-teal-800/80 dark:text-teal-200/80">
                  Day 1 starts here and can include stops on the way to the hotel. The last day finishes here instead of returning to the hotel.
                </p>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <div>
                    <label className="text-xs font-medium text-teal-900 dark:text-teal-200">Day 1 starting location</label>
                    <select
                      className="w-full px-3 py-2 border border-teal-300 dark:border-teal-700 rounded-lg text-sm bg-white dark:bg-slate-900"
                      value={startPlaceId}
                      onChange={(e) => setStartPlaceId(e.target.value)}
                      disabled={busy}
                    >
                      {!home && <option value="">Choose start (set Home in Settings)</option>}
                      {anchorChoices.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name}{p.city ? ` · ${p.city}` : ''}{p.is_home ? ' (default)' : ''}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="text-xs font-medium text-teal-900 dark:text-teal-200">Final day finishing place</label>
                    <select
                      className="w-full px-3 py-2 border border-teal-300 dark:border-teal-700 rounded-lg text-sm bg-white dark:bg-slate-900"
                      value={finishPlaceId}
                      onChange={(e) => setFinishPlaceId(e.target.value)}
                      disabled={busy}
                    >
                      {!home && <option value="">Choose finish (set Home in Settings)</option>}
                      {anchorChoices.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name}{p.city ? ` · ${p.city}` : ''}{p.is_home ? ' (default)' : ''}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>
              </div>

              {nearbyMap?.hotel && (
                <div className="space-y-2">
                  <h3 className="text-sm font-semibold">Nearby English Heritage</h3>
                  <p className="text-xs text-slate-500">
                    Hotel centred with 25 and 50 mile rings. Add sites to any day including Day 1 (en route from {startPlace?.name || 'home'} to the hotel).
                  </p>
                  <GrokNearbyMap
                    hotel={nearbyMap.hotel}
                    sites={nearbyMap.sites || []}
                    visitDays={nearbyMap.visit_days || []}
                    dayByPlaceId={dayByPlaceId}
                    onAddToDay={addSiteToDay}
                    onRemove={removeSite}
                  />
                </div>
              )}

              <div className="bg-slate-50 dark:bg-slate-800/60 rounded-xl border p-3 space-y-2">
                <div>
                  <label className="text-xs font-medium text-slate-500">Trip name</label>
                  <Input value={plan.trip.name} onChange={(e) => setTrip('name', e.target.value)} disabled={busy} />
                </div>
                <div className="grid grid-cols-2 gap-2">
                  <div>
                    <label className="text-xs font-medium text-slate-500">Start</label>
                    <Input type="date" value={plan.trip.start_date} onChange={(e) => setTrip('start_date', e.target.value)} disabled={busy} />
                  </div>
                  <div>
                    <label className="text-xs font-medium text-slate-500">End</label>
                    <Input type="date" value={plan.trip.end_date} onChange={(e) => setTrip('end_date', e.target.value)} disabled={busy} />
                  </div>
                </div>
                <div>
                  <label className="text-xs font-medium text-slate-500">Notes</label>
                  <Input value={plan.trip.notes} onChange={(e) => setTrip('notes', e.target.value)} disabled={busy} />
                </div>
              </div>

              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <h3 className="text-sm font-semibold">Places</h3>
                  <span className="text-xs text-slate-500">{plan.places.length} in draft</span>
                </div>
                {plan.places.length === 0 && (
                  <p className="text-sm text-slate-500">No places in the draft. Go back and try a clearer description.</p>
                )}
                {plan.places.map((place, index) => (
                  <div key={index} className="bg-white dark:bg-slate-900 rounded-xl border p-3 space-y-2">
                    <div className="flex items-center gap-2 flex-wrap">
                      {place.matched_place ? (
                        <Badge color="green">Matched</Badge>
                      ) : (
                        <Badge color="amber">Unmatched</Badge>
                      )}
                      <span className="text-xs text-slate-400">
                        {place.is_accommodation && (place.day_numbers || []).length > 1
                          ? `Nights ${(place.day_numbers || []).join(' and ')}`
                          : place.is_accommodation
                            ? `Night ${place.day_number}`
                            : `Day ${place.day_number}`}
                        {place.miles_from_hotel != null ? ` · ${place.miles_from_hotel} mi` : ''}
                      </span>
                      <div className="flex-1" />
                      <button
                        type="button"
                        onClick={() => removePlace(index)}
                        className="text-xs text-red-500 px-2"
                        disabled={busy}
                      >
                        Remove
                      </button>
                    </div>

                    {place.matched_place ? (
                      <PlaceCard place={place.matched_place} />
                    ) : (
                      <p className="text-xs text-amber-700 dark:text-amber-300">
                        No existing place found — a new one will be created on save.
                      </p>
                    )}

                    {place.is_accommodation && !place.matched_place && (
                      <div className="space-y-2 border-t border-slate-100 dark:border-slate-800 pt-2">
                        {place.lookup_busy && (
                          <p className="text-xs text-slate-500">Looking up website and pictures…</p>
                        )}
                        {place.lookup_error && (
                          <p className="text-xs text-amber-600">{place.lookup_error}</p>
                        )}
                        {place.image_url && (
                          <img src={place.image_url} alt="" className="w-full h-28 object-cover rounded-lg" />
                        )}
                        {(place.lookup_images || []).length > 0 && (
                          <div className="space-y-2">
                            <div className="text-xs text-slate-500">Choose a picture</div>
                            <div className="grid grid-cols-5 gap-2">
                              {place.lookup_images.map((src) => (
                                <button
                                  key={src}
                                  type="button"
                                  onClick={() => patchPlace(index, { image_url: src })}
                                  className={`rounded overflow-hidden border-2 ${
                                    place.image_url === src
                                      ? 'border-teal-600'
                                      : 'border-transparent hover:border-slate-300'
                                  }`}
                                  disabled={busy}
                                >
                                  <img src={src} alt="" className="w-full h-14 object-cover" />
                                </button>
                              ))}
                            </div>
                          </div>
                        )}
                        {place.lookup_done && !(place.lookup_images || []).length && !place.lookup_busy && (
                          <p className="text-xs text-slate-500">No pictures found for this hotel.</p>
                        )}
                      </div>
                    )}

                    <div className="flex gap-2">
                      <Input
                        className="flex-1"
                        value={place.name}
                        onChange={(e) => setPlace(index, 'name', e.target.value)}
                        onBlur={(e) => rematchPlace(index, e.target.value)}
                        placeholder="Place name"
                        disabled={busy}
                      />
                    </div>
                    {!place.matched_place && (
                      <div className="grid grid-cols-2 gap-2">
                        <div>
                          <label className="text-xs font-medium text-slate-500">City</label>
                          <Input value={place.city} onChange={(e) => setPlace(index, 'city', e.target.value)} disabled={busy} />
                        </div>
                        <div>
                          <label className="text-xs font-medium text-slate-500">Postcode</label>
                          <Input value={place.postcode} onChange={(e) => setPlace(index, 'postcode', e.target.value)} disabled={busy} />
                        </div>
                      </div>
                    )}
                    <div className="grid grid-cols-2 gap-2">
                      <div>
                        <label className="text-xs font-medium text-slate-500">
                          {place.is_accommodation ? 'Nights (e.g. 1,2)' : 'Day'}
                        </label>
                        {place.is_accommodation ? (
                          <Input
                            value={(place.day_numbers || [place.day_number]).join(',')}
                            onChange={(e) => {
                              const days = e.target.value
                                .split(/[,\s]+/)
                                .map((x) => Number(x))
                                .filter((n) => Number.isFinite(n) && n >= 1)
                              const unique = [...new Set(days)].sort((a, b) => a - b)
                              setPlan((p) => {
                                const places = p.places.map((placeRow, i) => {
                                  if (i !== index) return placeRow
                                  const nextDays = unique.length ? unique : [1]
                                  return { ...placeRow, day_numbers: nextDays, day_number: nextDays[0] }
                                })
                                return { ...p, places }
                              })
                            }}
                            disabled={busy}
                          />
                        ) : (
                          <Input
                            type="number"
                            min="1"
                            value={place.day_number}
                            onChange={(e) => setPlace(index, 'day_number', Math.max(1, Number(e.target.value) || 1))}
                            disabled={busy}
                          />
                        )}
                      </div>
                      <div>
                        <label className="text-xs font-medium text-slate-500">Category</label>
                        <select
                          className="w-full px-3 py-2 border border-slate-300 dark:border-slate-600 rounded-lg text-sm bg-white dark:bg-slate-800"
                          value={place.category}
                          onChange={(e) => setPlace(index, 'category', e.target.value)}
                          disabled={busy || !!place.matched_place}
                        >
                          {!categories.some((c) => c.name === place.category) && place.category && (
                            <option value={place.category}>{place.category}</option>
                          )}
                          {categories.map((c) => (
                            <option key={c.id ?? c.name} value={c.name}>{c.name}</option>
                          ))}
                        </select>
                      </div>
                    </div>
                    <label className="inline-flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        checked={!!place.is_accommodation}
                        onChange={(e) => setPlace(index, 'is_accommodation', e.target.checked)}
                        disabled={busy}
                      />
                      Overnight / hotel
                    </label>
                  </div>
                ))}
              </div>

              <button
                type="button"
                className="text-sm text-slate-500 underline"
                onClick={() => {
                  setPlan(null)
                  setNearbyMap(null)
                  setRouteDays([])
                  setStep('pick')
                  setError('')
                }}
                disabled={busy}
              >
                Back to description
              </button>
            </div>
          )}

          {error && <p className="text-sm text-red-500">{error}</p>}
        </div>

        <div className="flex gap-2 justify-end px-4 py-3 border-t border-slate-200 dark:border-slate-700">
          <Button variant="secondary" onClick={onClose} disabled={busy}>Cancel</Button>
          {!plan ? (
            <Button onClick={planWithGrok} disabled={busy || configured === false}>
              {busy ? 'Planning… (can take a minute)' : 'Plan with Grok'}
            </Button>
          ) : step === 'route' ? (
            <Button onClick={createTrip} disabled={busy || !routeDays.length}>
              {busy ? 'Creating…' : 'Create trip'}
            </Button>
          ) : (
            <Button onClick={planRoute} disabled={busy}>
              {busy ? 'Ordering route…' : 'Create trip'}
            </Button>
          )}
        </div>
      </div>
    </div>
  )
}
