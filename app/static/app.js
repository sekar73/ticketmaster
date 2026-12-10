let accessToken = null;
let expiryTimer = null;
let activeEventId = null;
let reservedTicketId = null;
let queueToken = null;

function byId(sel) {
  return document.querySelector(sel);
}

function setSession(session) {
  clearTimeout(expiryTimer);
  accessToken = session ? session.access_token : null;
  queueToken = null;
  reservedTicketId = null;
  byId('#auth').hidden = !!session;
  byId('#logout').hidden = !session;
  byId('#refresh-bookings').disabled = !session;
  byId('#account-status').textContent = session
    ? 'Signed in as ' + session.user.email
    : 'Sign in or create an account to reserve and book tickets.';
  byId('#bookings').textContent = session
    ? 'Loading your bookings…'
    : 'Sign in to see your bookings.';
  if (session) {
    expiryTimer = setTimeout(() => {
      setSession(null);
      bookingStatus('Your session expired. Sign in again.');
    }, session.expires_in * 1000);
  }
}

setSession(null);

byId('#logout').onclick = () => {
  setSession(null);
  bookingStatus('Signed out.');
};

async function api(path, options = {}) {
  const headers = {
    'Content-Type': 'application/json',
    ...(accessToken ? { Authorization: 'Bearer ' + accessToken } : {}),
    ...(options.headers || {}),
  };
  const res = await fetch(path, { ...options, headers });
  if (!res.ok) {
    if (res.status === 401 && accessToken) setSession(null);
    let detail = 'Request failed (' + res.status + ')';
    try {
      const e = await res.json();
      detail = typeof e.detail === 'string' ? e.detail : JSON.stringify(e.detail);
    } catch (_) {}
    throw Error(detail);
  }
  return res.status === 204 ? null : res.json();
}

function bookingStatus(text) {
  const el = byId('#booking-message');
  if (el) el.textContent = text;
}

async function authenticate(action) {
  const form = byId('#auth');
  if (!form.reportValidity()) return;
  const f = new FormData(form);
  const buttons = form.querySelectorAll('button');
  buttons.forEach(b => (b.disabled = true));
  try {
    const session = await api('/api/auth/' + action, {
      method: 'POST',
      body: JSON.stringify({ email: f.get('email'), password: f.get('password') }),
    });
    form.reset();
    byId('#auth-message').textContent = '';
    setSession(session);
    await loadBookings();
    if (activeEventId) await viewEvent(activeEventId, false);
  } catch (e) {
    byId('#auth-message').textContent = e.message;
  } finally {
    buttons.forEach(b => (b.disabled = false));
  }
}

byId('#auth').onsubmit = e => {
  e.preventDefault();
  return authenticate('login');
};
byId('#register').onclick = () => authenticate('register');

async function runSearch(params = {}) {
  const root = byId('#search-results');
  if (!root) return;
  try {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v) qs.set(k, v);
    }
    const query = qs.toString();
    const events = await api('/search' + (query ? '?' + query : ''));
    root.replaceChildren();
    if (!events.length) {
      root.textContent = 'No matching events found.';
      return;
    }
    for (const ev of events) {
      const card = document.createElement('div');
      card.className = 'card';
      const info = document.createElement('div');
      const title = document.createElement('strong');
      title.textContent = ev.name;
      const badge = document.createElement('span');
      badge.className = 'badge';
      badge.textContent = ev.type;
      title.append(badge);
      if (ev.requires_queue) {
        const qBadge = document.createElement('span');
        qBadge.className = 'badge warn';
        qBadge.textContent = 'Queue';
        title.append(qBadge);
      }
      const p1 = document.createElement('p');
      p1.textContent = ev.performer_name + ' · ' + ev.venue_name + ' (' + ev.location + ')';
      const p2 = document.createElement('p');
      const priceText = ev.min_price != null ? '$' + ev.min_price + '–$' + ev.max_price : 'Sold out';
      p2.textContent = new Date(ev.event_date).toLocaleString() + ' · ' + ev.available_tickets + ' available · ' + priceText;
      info.append(title, p1, p2);
      const btn = document.createElement('button');
      btn.textContent = 'View seats →';
      btn.onclick = () => viewEvent(ev.id);
      card.append(info, btn);
      root.append(card);
    }
  } catch (e) {
    root.textContent = e.message;
  }
}

async function viewEvent(eventId, clearMessage = true) {
  activeEventId = eventId;
  const panel = byId('#event-panel');
  panel.hidden = false;
  if (clearMessage) bookingStatus('');
  try {
    const ev = await api('/api/events/' + eventId);
    byId('#event-title').textContent = ev.name;
    byId('#event-meta').textContent =
      ev.performer.name + ' · ' + ev.venue.name + ' (' + ev.venue.location + ') · ' +
      new Date(ev.event_date).toLocaleString() + ' · Redis cache: ' + (ev.cache_hit ? 'HIT' : 'MISS');

    const queueBox = byId('#queue-box');
    queueBox.hidden = !ev.requires_queue;
    if (ev.requires_queue) {
      byId('#queue-status-text').textContent = queueToken
        ? 'Admitted to booking room (queue token active).'
        : 'Virtual waiting queue required before reserving seats.';
    }

    const grid = byId('#seat-map');
    grid.replaceChildren();
    let mineTicket = null;
    for (const t of ev.tickets) {
      const btn = document.createElement('button');
      btn.type = 'button';
      const cls = t.locked_by_me ? 'mine' : t.status;
      btn.className = 'seat ' + cls;
      btn.disabled = t.status === 'booked' || (t.status === 'reserved' && !t.locked_by_me);
      btn.innerHTML = '';
      const s1 = document.createElement('div');
      s1.textContent = t.seat;
      const s2 = document.createElement('small');
      s2.textContent = '$' + t.price + ' · ' + (t.locked_by_me ? 'held by you' : t.status);
      btn.append(s1, s2);
      if (t.locked_by_me) mineTicket = t;
      btn.onclick = () => reserveSeat(t.id);
      grid.append(btn);
    }

    const checkoutBox = byId('#checkout-box');
    if (mineTicket) {
      reservedTicketId = mineTicket.id;
      checkoutBox.hidden = false;
      byId('#reservation-info').textContent =
        'Seat ' + mineTicket.seat + ' ($' + mineTicket.price + ') locked for up to 10 minutes.';
    } else {
      reservedTicketId = null;
      checkoutBox.hidden = true;
    }
  } catch (e) {
    bookingStatus(e.message);
  }
}

async function joinQueue() {
  if (!accessToken) {
    bookingStatus('Sign in first to join the waiting queue.');
    return;
  }
  try {
    const res = await api('/api/queue/' + activeEventId + '/join', { method: 'POST' });
    if (res.status === 'admitted') {
      queueToken = res.queue_token;
      byId('#queue-status-text').textContent = 'Admitted! You can now reserve a seat.';
    } else {
      byId('#queue-status-text').textContent = 'In queue: position #' + res.position;
    }
  } catch (e) {
    bookingStatus(e.message);
  }
}

async function checkQueue() {
  if (!accessToken) return;
  try {
    const res = await api('/api/queue/' + activeEventId + '/status');
    if (res.status === 'admitted') {
      queueToken = res.queue_token;
      byId('#queue-status-text').textContent = 'Admitted! You can now reserve a seat.';
    } else {
      byId('#queue-status-text').textContent = 'Queue status: ' + res.status + (res.position ? ' (#' + res.position + ')' : '');
    }
  } catch (e) {
    bookingStatus(e.message);
  }
}

async function reserveSeat(ticketId) {
  if (!accessToken) {
    bookingStatus('Sign in first to reserve a seat.');
    return;
  }
  try {
    await api('/api/bookings/reserve', {
      method: 'POST',
      headers: queueToken ? { 'X-Queue-Token': queueToken } : {},
      body: JSON.stringify({ ticket_id: ticketId, queue_token: queueToken }),
    });
    bookingStatus('Seat locked in Redis for 10 minutes. Complete Stripe payment below.');
    await viewEvent(activeEventId, false);
  } catch (e) {
    bookingStatus(e.message);
  }
}

async function loadBookings() {
  if (!accessToken) return;
  const root = byId('#bookings');
  try {
    const rows = await api('/api/bookings');
    root.replaceChildren();
    if (!rows.length) {
      root.textContent = 'No confirmed bookings yet.';
      return;
    }
    for (const b of rows) {
      const card = document.createElement('div');
      card.className = 'card';
      const info = document.createElement('div');
      const seats = b.tickets.map(t => t.seat + ' (' + t.event_name + ')').join(', ');
      const title = document.createElement('strong');
      title.textContent = 'Booking #' + b.id + ' · $' + b.total_amount;
      const p = document.createElement('p');
      p.textContent = seats + ' · Stripe: ' + b.payment_intent_id;
      info.append(title, p);
      card.append(info);
      root.append(card);
    }
  } catch (e) {
    root.textContent = e.message;
  }
}

if (byId('#search-form')) {
  byId('#search-form').onsubmit = e => {
    e.preventDefault();
    const f = new FormData(e.target);
    runSearch({
      term: f.get('term'),
      location: f.get('location'),
      type: f.get('type'),
      date: f.get('date'),
    });
  };
  byId('#reset-search').onclick = () => {
    byId('#search-form').reset();
    runSearch();
  };
  byId('#refresh-event').onclick = () => activeEventId && viewEvent(activeEventId);
  byId('#join-queue').onclick = joinQueue;
  byId('#check-queue').onclick = checkQueue;
  byId('#release-lock').onclick = async () => {
    if (!reservedTicketId) return;
    try {
      await api('/api/bookings/release', {
        method: 'POST',
        body: JSON.stringify({ ticket_id: reservedTicketId }),
      });
      bookingStatus('Reservation lock released.');
      await viewEvent(activeEventId, false);
    } catch (e) {
      bookingStatus(e.message);
    }
  };
  byId('#confirm-form').onsubmit = async e => {
    e.preventDefault();
    if (!reservedTicketId) return;
    const f = new FormData(e.target);
    try {
      const res = await api('/api/bookings/confirm', {
        method: 'POST',
        body: JSON.stringify({
          ticket_id: reservedTicketId,
          payment_details: { payment_method: f.get('payment_method'), currency: 'usd' },
        }),
      });
      bookingStatus('Booking #' + res.id + ' confirmed! Payment: ' + res.payment_intent_id);
      queueToken = null;
      await viewEvent(activeEventId, false);
      await loadBookings();
    } catch (e) {
      bookingStatus(e.message);
    }
  };
  byId('#refresh-bookings').onclick = loadBookings;
  runSearch();
}
