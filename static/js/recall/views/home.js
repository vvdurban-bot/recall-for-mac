/* Recall — Home / Memory Hub. Archive stats + an ask box + recent records. */
(function () {
    'use strict';
    const R = window.Recall, U = R.util, UI = R.ui;
    const T = (k, v) => R.t(k, v);

    async function render(ctx) {
        ctx.mount.innerHTML = `
            <div class="rc-pagehead">
                <div class="rc-eyebrow">${T('library.home.eyebrow')}</div>
                <h1 class="rc-pagehead__title" style="font-size:var(--rc-t-display)">${T('library.home.title')}</h1>
                <p class="rc-pagehead__lede">${T('library.home.lede')}</p>
            </div>
            <div class="rc-ask__bar" style="margin-bottom:32px">
                <textarea id="rcHomeAsk" placeholder="${U.esc(T('library.home.askPh'))}"></textarea>
                <button class="rc-btn rc-btn--primary" id="rcHomeAskGo"><i class="fa-solid fa-paper-plane"></i></button>
            </div>
            <section class="rc-today" id="rcHomeToday" aria-live="polite"></section>
            <div class="rc-stats" id="rcHomeStats"></div>
            <section class="rc-act" id="rcHomeAct" hidden></section>
            <div class="rc-pagehead__row" style="margin-bottom:12px">
                <h2 style="font-size:var(--rc-t-h2)">${T('library.home.recent')}</h2>
                <a class="rc-btn rc-btn--ghost rc-btn--sm" href="/library">${T('library.home.all')} <i class="fa-solid fa-arrow-right"></i></a>
            </div>
            <div class="rc-list" id="rcHomeRecent"></div>`;

        const ask = ctx.mount.querySelector('#rcHomeAsk');
        const fire = () => { const q = ask.value.trim(); R.router.navigate('/ask' + (q ? '?q=' + encodeURIComponent(q) : '')); };
        ctx.mount.querySelector('#rcHomeAskGo').addEventListener('click', fire);
        ask.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); fire(); } });

        renderToday(ctx, null);
        renderStats(ctx);
        renderActivity(ctx);
        renderRecent(ctx);
    }

    // ============================================================
    // "Today": the day at a glance — calendar + recordings on a timeline (a "now" line on the
    // current day, past items muted), the busiest Telegram chats and the day's letters.
    // ‹ › step through days. Data: GET /api/memory/day?date=YYYY-MM-DD.
    // ============================================================
    function shiftDay(iso, delta) {
        const [y, m, d] = iso.split('-').map(Number);
        const dt = new Date(y, m - 1, d + delta);
        return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`;
    }

    async function renderToday(ctx, date) {
        const box = ctx.mount.querySelector('#rcHomeToday');
        if (!box) return;
        if (!box.innerHTML) box.innerHTML = UI.skeletonList ? UI.skeletonList(3) : '';
        let d;
        try { d = await R.api.get('/api/memory/day' + (date ? '?date=' + date : ''), { retries: 0 }); }
        catch (err) {
            if (!ctx.isCurrent()) return;
            box.innerHTML = UI.error((err && err.message) || T('library.home.today.fail'), { retry: true });
            UI.bindErrorRetry(box, () => renderToday(ctx, date));
            return;
        }
        if (!ctx.isCurrent() || !d || !d.success) return;

        const lang = R.i18n.lang || document.documentElement.lang || 'uk';
        const [y, m, dd] = d.date.split('-').map(Number);
        const full = new Intl.DateTimeFormat(lang, { weekday: 'long', day: 'numeric', month: 'long' })
            .format(new Date(y, m - 1, dd));
        const rel = d.date === d.today ? T('library.home.today.today')
            : d.date === shiftDay(d.today, -1) ? T('library.home.today.yesterday')
            : d.date === shiftDay(d.today, 1) ? T('library.home.today.tomorrow') : '';
        const isToday = d.date === d.today, isPast = d.date < d.today;
        const href = (kind, id, name) => '/transcript/' + U.slug(id, name || '');

        // Timeline: on today, a "now" line goes before the first item that has not ended yet.
        let nowPlaced = !isToday;
        const items = [];
        (d.schedule || []).forEach(s => {
            const ends = s.end || s.time;
            const past = isPast || (isToday && ends <= d.now);
            if (!nowPlaced && !past) {
                items.push(`<li class="rc-today__now"><span>${T('library.home.today.now')} ${U.esc(d.now)}</span></li>`);
                nowPlaced = true;
            }
            const icon = s.kind === 'recording' ? 'fa-microphone' : 'fa-calendar';
            const meta = [];
            if (s.kind === 'recording') meta.push(T('library.home.today.recording'));
            if (s.people) meta.push(T('library.home.today.people', { count: s.people }));
            if (s.recorded) meta.push(`<span class="rc-today__badge">${T('library.home.today.recorded')}</span>`);
            const title = U.esc(s.title || '—');
            const titleHtml = s.kind === 'recording'
                ? `<a href="${href('rec', s.id, s.title)}">${title}</a>` : title;
            items.push(`<li class="rc-today__ev${past ? ' is-past' : ''}" data-kind="${s.kind}">
                <span class="rc-today__t">${U.esc(s.time || '')}${s.end ? `<small>${U.esc(s.end)}</small>` : ''}</span>
                <span class="rc-today__dot"><i class="fa-solid ${icon}"></i></span>
                <div class="rc-today__body"><div class="rc-today__title">${titleHtml}</div>
                ${meta.length ? `<div class="rc-today__meta">${meta.join(' · ')}</div>` : ''}</div></li>`);
        });
        if (!nowPlaced && (d.schedule || []).length) {
            items.push(`<li class="rc-today__now"><span>${T('library.home.today.now')} ${U.esc(d.now)}</span></li>`);
        }
        const allDay = (d.all_day || []).map(a =>
            `<span class="rc-today__chip">${U.esc(a.title)}</span>`).join('');
        const schedule = items.length
            ? `<ol class="rc-today__line">${items.join('')}</ol>`
            : `<p class="rc-today__empty">${T('library.home.today.noEvents')}</p>`;

        const tgRows = (d.telegram || []).map(c =>
            `<li><a href="${href('tg', c.id, c.chat)}"><span class="rc-today__name">${U.esc(c.chat || '—')}</span>`
            + `<b>${R.i18n.num(c.count)}</b><time>${U.esc(c.last || '')}</time></a></li>`).join('');
        const tgMore = d.telegram_chats > (d.telegram || []).length
            ? `<li class="rc-today__more">${T('library.home.today.more', { count: R.i18n.num(d.telegram_chats - d.telegram.length) })}</li>` : '';
        const tgHead = d.telegram_total
            ? `${T('library.home.today.tgSummary', { count: d.telegram_total })} ${T('library.home.today.tgChats', { count: d.telegram_chats })}` : '';
        const mailRows = (d.email || []).map(e =>
            `<li><a href="${href('mail', e.id, e.subject)}"><span class="rc-today__name">${U.esc(e.subject || '—')}</span>`
            + `<small>${U.esc(e.from || '')}</small></a></li>`).join('');
        const mailMore = d.email_total > (d.email || []).length
            ? `<li class="rc-today__more">${T('library.home.today.more', { count: R.i18n.num(d.email_total - d.email.length) })}</li>` : '';

        box.innerHTML = `
            <header class="rc-today__head">
                <div>
                    <h2 class="rc-today__h">${U.esc(rel || full)}</h2>
                    ${rel ? `<div class="rc-today__date">${U.esc(full)}</div>` : ''}
                </div>
                <div class="rc-today__nav">
                    ${isToday ? '' : `<button class="rc-btn rc-btn--ghost rc-btn--sm" data-go="${d.today}">${T('library.home.today.back')}</button>`}
                    <button class="rc-iconbtn" data-go="${shiftDay(d.date, -1)}" aria-label="${U.esc(T('library.home.today.prev'))}" title="${U.esc(T('library.home.today.prev'))}"><i class="fa-solid fa-chevron-left"></i></button>
                    <button class="rc-iconbtn" data-go="${shiftDay(d.date, 1)}" aria-label="${U.esc(T('library.home.today.next'))}" title="${U.esc(T('library.home.today.next'))}"><i class="fa-solid fa-chevron-right"></i></button>
                </div>
            </header>
            <div class="rc-today__grid">
                <div class="rc-today__col">
                    <h3 class="rc-today__sub">${T('library.home.today.schedule')}</h3>
                    ${allDay ? `<div class="rc-today__allday"><span>${T('library.home.today.allDay')}</span>${allDay}</div>` : ''}
                    ${schedule}
                </div>
                <div class="rc-today__col">
                    <h3 class="rc-today__sub">${T('library.home.today.tg')}${tgHead ? `<span>${tgHead}</span>` : ''}</h3>
                    ${tgRows ? `<ul class="rc-today__list">${tgRows}${tgMore}</ul>` : `<p class="rc-today__empty">${T('library.home.today.noTg')}</p>`}
                    <h3 class="rc-today__sub">${T('library.home.today.mail')}${d.email_total ? `<span>${R.i18n.num(d.email_total)}</span>` : ''}</h3>
                    ${mailRows ? `<ul class="rc-today__list rc-today__list--mail">${mailRows}${mailMore}</ul>` : `<p class="rc-today__empty">${T('library.home.today.noMail')}</p>`}
                </div>
            </div>`;
        box.querySelectorAll('[data-go]').forEach(b =>
            b.addEventListener('click', () => renderToday(ctx, b.dataset.go)));
    }

    // ============================================================
    // "Archive by month": stacked columns, one per calendar month (last 12), by source.
    // Plain HTML (no chart library): columns <= 24px, 2px surface gap between segments,
    // 4px rounded top, hairline grid, one direct label (the peak), hover/focus tooltip,
    // a legend and a table view. Click on a month → Library filtered to that month.
    // Colors: --rc-act-* in recall.css (validated categorical set, light surface).
    // ============================================================
    async function renderActivity(ctx) {
        const box = ctx.mount.querySelector('#rcHomeAct');
        let d;
        try { d = await R.api.get('/api/memory/activity?months=12', { retries: 0 }); }
        catch (err) { console.warn('[home] activity failed:', err && err.message); return; }
        if (!ctx.isCurrent() || !d || !d.success) return;
        const series = d.series || [];
        const months = d.months || [];
        const lang = R.i18n.lang || document.documentElement.lang || 'uk';
        const num = (n) => R.i18n.num(n);
        const compact = new Intl.NumberFormat(lang, { notation: 'compact', maximumFractionDigits: 1 });
        const monthFmt = new Intl.DateTimeFormat(lang, { month: 'short' });
        const longFmt = new Intl.DateTimeFormat(lang, { month: 'long', year: 'numeric' });
        const srcName = (s) => T('library.home.act.src.' + s);

        const rows = months.map(m => {
            const [y, mo] = m.month.split('-').map(Number);
            const total = series.reduce((a, s) => a + (m[s] || 0), 0);
            const last = new Date(y, mo, 0).getDate();
            return {
                m, y, mo, total,
                short: monthFmt.format(new Date(y, mo - 1, 1)).replace('.', ''),
                long: longFmt.format(new Date(y, mo - 1, 1)),
                href: `/library?since=${m.month}-01&until=${m.month}-${String(last).padStart(2, '0')}`,
            };
        });
        const max = Math.max(0, ...rows.map(r => r.total));
        const docsNote = d.documents_undated
            ? `<p class="rc-act__note">${U.esc(T('library.home.act.docs', { count: num(d.documents_undated) }))}</p>` : '';
        if (!series.length || !max) {
            box.innerHTML = `<h2 class="rc-act__title">${T('library.home.act.title')}</h2>
                <p class="rc-act__note">${T('library.home.act.empty')}</p>${docsNote}`;
            box.hidden = false;
            return;
        }

        // Clean ticks: a 1/2/5 × 10^k step giving at most 4 intervals.
        const raw = max / 4, pow = Math.pow(10, Math.floor(Math.log10(raw)));
        const step = [1, 2, 5, 10].map(k => k * pow).find(s => s >= raw);
        const top = Math.ceil(max / step) * step;
        const ticks = [];
        for (let v = 0; v <= top; v += step) ticks.push(v);
        const fmtTick = (v) => (top >= 10000 ? compact.format(v) : num(v));
        const peak = rows.reduce((a, r) => (r.total > a.total ? r : a), rows[0]);

        const legend = series.map(s =>
            `<li><i class="rc-act__sw" data-src="${s}"></i>${U.esc(srcName(s))}</li>`).join('');
        const grid = ticks.map(v =>
            `<div class="rc-act__tick" style="bottom:${(v / top) * 100}%"><span>${fmtTick(v)}</span></div>`).join('');
        const cols = rows.map((r, i) => {
            const segs = series.filter(s => r.m[s] > 0).map(s =>
                `<i class="rc-act__seg" data-src="${s}" style="flex-grow:${r.m[s]}"></i>`).join('');
            const h = (r.total / top) * 100;
            const label = r === peak ? `<span class="rc-act__peak" style="bottom:${h}%">${num(r.total)}</span>` : '';
            const aria = `${r.long}: ${series.map(s => srcName(s) + ' ' + num(r.m[s] || 0)).join(', ')}`;
            const xl = (i === 0 || r.mo === 1) ? `${r.short} ${String(r.y).slice(2)}` : r.short;
            return `<a class="rc-act__col" href="${r.href}" data-i="${i}" style="--i:${i}" aria-label="${U.esc(aria)}">
                    <span class="rc-act__bar" style="height:${h}%">${segs}</span>${label}
                    <span class="rc-act__x">${U.esc(xl)}</span></a>`;
        }).join('');
        const table = `<table class="rc-act__tbl"><thead><tr><th>${T('library.home.act.month')}</th>`
            + series.map(s => `<th>${U.esc(srcName(s))}</th>`).join('') + `<th>${T('library.home.act.total')}</th></tr></thead><tbody>`
            + rows.map(r => `<tr><td>${U.esc(r.long)}</td>` + series.map(s => `<td>${num(r.m[s] || 0)}</td>`).join('')
                + `<td>${num(r.total)}</td></tr>`).join('') + '</tbody></table>';

        box.innerHTML = `
            <div class="rc-act__head">
                <h2 class="rc-act__title">${T('library.home.act.title')}</h2>
                <ul class="rc-act__legend">${legend}</ul>
            </div>
            <div class="rc-act__plot" role="img" aria-label="${U.esc(T('library.home.act.aria'))}">
                <div class="rc-act__grid">${grid}</div>
                <div class="rc-act__cols">${cols}</div>
                <div class="rc-act__tip" hidden></div>
            </div>
            ${docsNote}
            <details class="rc-act__more"><summary>${T('library.home.act.table')}</summary>${table}</details>`;
        box.hidden = false;

        const tip = box.querySelector('.rc-act__tip');
        const plot = box.querySelector('.rc-act__plot');
        const show = (col) => {
            const r = rows[Number(col.dataset.i)];
            tip.innerHTML = `<div class="rc-act__tiph">${U.esc(r.long)}</div>`
                + series.map(s => `<div class="rc-act__tipr"><i class="rc-act__sw" data-src="${s}"></i>`
                    + `<span>${U.esc(srcName(s))}</span><b>${num(r.m[s] || 0)}</b></div>`).join('')
                + `<div class="rc-act__tipr rc-act__tipr--total"><span>${T('library.home.act.total')}</span><b>${num(r.total)}</b></div>`
                + `<div class="rc-act__tipf">${T('library.home.act.open')}</div>`;
            tip.hidden = false;
            const pr = plot.getBoundingClientRect(), cr = col.getBoundingClientRect();
            const w = tip.offsetWidth;
            let left = cr.left - pr.left + cr.width / 2 - w / 2;
            left = Math.max(0, Math.min(left, pr.width - w));
            tip.style.left = left + 'px';
            box.querySelectorAll('.rc-act__col.is-hover').forEach(c => c.classList.remove('is-hover'));
            col.classList.add('is-hover');
        };
        const hide = () => {
            tip.hidden = true;
            box.querySelectorAll('.rc-act__col.is-hover').forEach(c => c.classList.remove('is-hover'));
        };
        box.querySelectorAll('.rc-act__col').forEach(col => {
            col.addEventListener('mouseenter', () => show(col));
            col.addEventListener('focus', () => show(col));
            col.addEventListener('blur', hide);
        });
        plot.addEventListener('mouseleave', hide);
    }

    async function renderStats(ctx) {
        const box = ctx.mount.querySelector('#rcHomeStats');
        try {
            const s = R.state.stats || await R.api.stats();
            if (!ctx.isCurrent()) return;
            const sum = (o) => o ? Object.values(o).reduce((a, b) => a + (b || 0), 0) : 0;
            const tiles = [
                { n: s.transcriptions ? s.transcriptions.total : 0, l: T('library.home.tile.records'), href: '/library' },
                { n: sum(s.entities_significant), l: T('library.home.tile.entities'), href: '/entities' },
                { n: s.tasks_open_own || 0, l: T('library.home.tile.tasks'), href: '/tasks' },
                { n: s.chunks || 0, l: T('library.home.tile.chunks'), href: '/ask' },
            ];
            box.innerHTML = tiles.map(t =>
                `<div class="rc-stat" data-href="${t.href}"><div class="rc-stat__n">${R.i18n.num(t.n || 0)}</div><div class="rc-stat__l">${t.l}</div></div>`
            ).join('');
            box.querySelectorAll('.rc-stat').forEach(el => el.addEventListener('click', () => R.router.navigate(el.dataset.href)));
        } catch (err) {
            if (!ctx.isCurrent()) return;
            // T5.5: a failed stats load must read as "broken, retry" — not
            // silently blank, which a user can't tell apart from "archive is
            // genuinely empty" (zero-value tiles already render fine above).
            box.innerHTML = UI.error((err && err.message) || T('library.home.statsFail'), { retry: true });
            UI.bindErrorRetry(box, () => renderStats(ctx));
        }
    }

    async function renderRecent(ctx) {
        const box = ctx.mount.querySelector('#rcHomeRecent');
        box.innerHTML = UI.skeletonList(5);
        try {
            await UI.loadCategories();   // warm cache — UI.catChip(id) reads Recall.state.categories itself (C9)
            const data = await R.api.history({ per_page: 6 });
            if (!ctx.isCurrent()) return;
            const rows = data.transcriptions || [];
            if (!rows.length) {
                // T5.5: empty archive is a dead end without a direct way forward.
                const actions = [
                    { label: T('library.home.upload'), icon: 'fa-upload', href: '/upload', primary: true },
                    { label: T('library.home.record'), icon: 'fa-microphone', href: '/record' },
                ];
                box.innerHTML = UI.empty(T('library.home.empty.title'), T('library.home.empty.body'), 'fa-box-open', actions);
                return;
            }
            box.innerHTML = rows.map(t => {
                const href = '/transcript/' + U.slug(t.id, t.display_name || t.source_name);
                const thumb = t.youtube_thumbnail
                    ? `<img class="rc-rec__thumb" src="${U.esc(t.youtube_thumbnail)}" alt="" loading="lazy">`
                    : `<div class="rc-rec__icon"><i class="${U.SRC_ICON[t.source_type] || 'fa-solid fa-file'}"></i></div>`;
                return `<div class="rc-rec" data-href="${U.esc(href)}">${thumb}
                    <div class="rc-rec__body"><div class="rc-rec__title">${U.esc(t.display_name || t.source_name || ('#' + t.id))}</div>
                    <div class="rc-rec__meta">${UI.srcBadge(t.source_type)}<span>${U.fmtDate(t.created_at)}</span></div></div>
                    <div class="rc-rec__aside">${UI.catChip(t.category_id)}</div></div>`;
            }).join('');
            box.querySelectorAll('.rc-rec').forEach(el => el.addEventListener('click', () => R.router.navigate(el.dataset.href)));
        } catch (err) {
            if (!ctx.isCurrent()) return;
            box.innerHTML = UI.error(err.message, { retry: true });
            UI.bindErrorRetry(box, () => renderRecent(ctx));
        }
    }

    R.views.home = { render, destroy() {} };
})();
