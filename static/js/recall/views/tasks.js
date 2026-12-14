/* Recall — Tasks (action items) dashboard. Wraps /api/memory/action-items.

   This is NOT a to-do list but a digest of commitments with a seven-month tail: open
   tasks ~1.5k, only every fifth has a deadline, overdue ones number in the hundreds. So the screen
   is built around TIME TO ACTION, not around ingest order:

   · buckets «Протерміновано / Найближчі 7 днів / Пізніше / Без дати» —
  mutually exclusive, the counters come from the backend (`windows`) and are therefore
  truthful even when the list itself is cut by the limit;
   · the owner facet — 800+ tasks are linked to the graph, and "whose is this" narrows
  more strongly than any other filter;
   · the status pill only on EXCEPTIONS (overdue / stale / duplicate):
  "open" on each of 1480 rows is noise, not information.
*/
(function () {
    'use strict';
    const R = window.Recall, U = R.util, UI = R.ui;
    const T = (k, v) => R.t(k, v);

    // Every status of `commitments.STATUSES` (ADR-056) + all. `legacy` is reachable only
    // through its own chip: the backend leaves it out of `all`.
    const STATUSES = [
        { k: 'proposed', label: T('knowledge.tasks.status.proposed') },
        { k: 'open', label: T('knowledge.tasks.status.open') },
        { k: 'done', label: T('knowledge.tasks.status.done') },
        // Track 1: sweep_stale moves long-overdue items to 'stale'. Without
        // this chip thousands of such tasks are unreachable from the UI altogether.
        { k: 'stale', label: T('knowledge.tasks.status.stale') },
        { k: 'cancelled', label: T('knowledge.tasks.status.cancelled') },
        { k: 'expired', label: T('knowledge.tasks.status.expired') },
        { k: 'rejected', label: T('knowledge.tasks.status.rejected') },
        { k: 'legacy', label: T('knowledge.tasks.status.legacy') },
        { k: 'all', label: T('knowledge.tasks.status.all') },
    ];
    // Statuses a decision may start from (mirrors commitments._DECISION_FROM).
    const APPROVE_FROM = ['proposed', 'expired', 'rejected', 'legacy'];
    // A deadline moves only on a live task; a new date on a stale one brings it back to work.
    const MOVABLE = ['open', 'stale'];
    const JOINT_OWNER = /[,;&/+]|\s(?:та|і|и|and)\s/i;
    let duePicker = null;     // closes the open picker
    let selfOwner = null;     // the archive owner's name, as on the owner chips
    const REJECT_FROM = ['proposed', 'expired'];
    const FOR_WHOM = {
        owner: T('knowledge.tasks.forWhom.owner'),
        promised_to_owner: T('knowledge.tasks.forWhom.promisedToOwner'),
        third_party: T('knowledge.tasks.forWhom.thirdParty'),
    };
    const IMPORTANCE = {
        1: T('knowledge.tasks.importance.low'),
        2: T('knowledge.tasks.importance.normal'),
        3: T('knowledge.tasks.importance.high'),
    };
    // error_code -> dictionary key for the decision / undo toasts.
    const ERR_KEY = {
        INVALID_TRANSITION: 'knowledge.tasks.err.invalidTransition',
        UNDO_NOT_LAST: 'knowledge.tasks.err.undoNotLast',
        NOT_FOUND: 'knowledge.tasks.err.notFound',
    };
    function errText(err) {
        const code = err && err.body && err.body.error_code;
        return ERR_KEY[code] ? T(ERR_KEY[code]) : T('knowledge.tasks.err.generic');
    }
    // Period — by the date of the source record. "all" = no time limit.
    // «Сьогодні» is the exception: tasks whose DEADLINE is today (owner 2026-11-09).
    const PERIODS = [
        { k: 'today', label: T('knowledge.tasks.period.today') },
        { k: '24h', label: T('knowledge.tasks.period.24h') },
        { k: '7d', label: T('knowledge.tasks.period.7d') },
        { k: 'month', label: T('knowledge.tasks.period.month') },
        { k: 'year', label: T('knowledge.tasks.period.year') },
        { k: 'all', label: T('knowledge.tasks.period.all') },
    ];
    // Order = order of urgency. `lead` — how many rows we show right away;
    // «Без дати» is collapsed because it is archaeology, not a plan for today.
    const BUCKETS = [
        { k: 'overdue', label: T('knowledge.tasks.bucket.overdue'), tone: 'err', lead: 25 },
        { k: 'soon', label: T('knowledge.tasks.bucket.soon'), tone: 'accent', lead: 50 },
        { k: 'later', label: T('knowledge.tasks.bucket.later'), tone: 'plain', lead: 25 },
        { k: 'no_date', label: T('knowledge.tasks.bucket.noDate'), tone: 'muted', lead: 0 },
    ];
    const PAGE = 50;    // how many we fetch per one "show more"

    let listEl = null, cats = null, state = null, inbox = [];
    // How many rows are already loaded in each bucket + whether it is expanded.
    let shown = {}, opened = {}, windows = {}, owners = [];
    let voiceClose = null;

    // C9: the same filter bar as on Library/Media library/Graph, duplicated
    // on purpose (09 — only shared helpers, not a shared filter-bar component).
    const FILTER_HINT = T('knowledge.tasks.filterHint');

    async function render(ctx) {
        cats = await UI.loadCategories();
        if (UI.loadTags) await UI.loadTags();
        state = {
            status: ctx.query.status || 'open',
            category_id: ctx.query.category_id || '',
            tags: (ctx.query.tags || '').split(',').map(s => s.trim()).filter(Boolean),
            since: ctx.query.since || '',
            until: ctx.query.until || '',
            period: ctx.query.period || 'all',
            // 'me' = the archive owner, '' = everyone. Only tasks of other people need asking for.
            owner: ctx.query.owner === 'all' ? '' : (ctx.query.owner || 'me'),
        };
        if (!PERIODS.some(p => p.k === state.period)) state.period = 'all';
        if (!STATUSES.some(s => s.k === state.status)) state.status = 'open';
        shown = {}; opened = {}; windows = {}; owners = [];

        const tagSel = UI.tagOptions ? UI.tagOptions(state.tags) : '<select multiple class="rc-select rc-select--sm" disabled></select>';

        ctx.mount.innerHTML = `
            <div class="rc-pagehead">
                <div class="rc-eyebrow">${T('knowledge.tasks.eyebrow')}</div>
                <h1 class="rc-pagehead__title">${T('knowledge.tasks.title')}</h1>
                <p class="rc-pagehead__lede">${T('knowledge.tasks.lede')}</p>
            </div>
            <div class="rc-toolbar">
                <div class="rc-filterbar rc-toolbar__grow" id="rcTaskFilters"></div>
                <button class="rc-btn rc-btn--primary" id="rcTaskCreate"><i class="fa-solid fa-microphone"></i> ${T('knowledge.tasks.voice.create')}</button>
            </div>
            <div class="rc-toolbar" id="rcTaskTagPeriod">
                <div id="rcTaskTagsWrap">${tagSel}</div>
                <input type="date" class="rc-input rc-select--sm" id="rcTaskSince" value="${U.esc(state.since)}" title="${T('knowledge.filter.sinceTitle')}">
                <input type="date" class="rc-input rc-select--sm" id="rcTaskUntil" value="${U.esc(state.until)}" title="${T('knowledge.filter.untilTitle')}">
            </div>
            <div id="rcTaskHint"></div>
            <div class="rc-periodrow">
                <span class="rc-periodrow__lbl rc-mono"><i class="fa-regular fa-clock"></i> ${T('knowledge.tasks.period')}</span>
                <div class="rc-period" id="rcTaskPeriod"></div>
            </div>
            <div class="rc-ownerrow" id="rcTaskDirs"></div>
            <div class="rc-ownerrow" id="rcTaskOwners"></div>
            <div id="rcTaskList"></div>`;
        listEl = ctx.mount.querySelector('#rcTaskList');

        const fb = ctx.mount.querySelector('#rcTaskFilters');
        fb.innerHTML = STATUSES.map(s => `<button class="rc-chip${s.k === state.status ? ' is-active' : ''}" data-s="${s.k}">${s.label} <span class="rc-chip__n"></span></button>`).join('');
        fb.addEventListener('click', (e) => {
            const b = e.target.closest('.rc-chip'); if (!b) return;
            state.status = b.dataset.s;
            fb.querySelectorAll('.rc-chip').forEach(c => c.classList.toggle('is-active', c === b));
            reset(); sync(); load(ctx);
        });

        const pb = ctx.mount.querySelector('#rcTaskPeriod');
        pb.innerHTML = PERIODS.map(p => `<button class="rc-period__btn${p.k === state.period ? ' is-active' : ''}" data-p="${p.k}">${p.label}</button>`).join('');
        pb.addEventListener('click', (e) => {
            const b = e.target.closest('.rc-period__btn'); if (!b) return;
            state.period = b.dataset.p;
            pb.querySelectorAll('.rc-period__btn').forEach(c => c.classList.toggle('is-active', c === b));
            reset(); sync(); load(ctx);
        });

        ctx.mount.querySelector('#rcTaskCreate').addEventListener('click', () => openVoiceTask(ctx));
        ctx.mount.querySelector('#rcTaskDirs').addEventListener('click', (e) => {
            const b = e.target.closest('[data-dir]'); if (!b) return;
            state.category_id = b.dataset.dir;
            reset(); sync(); load(ctx);
        });

        const tagSelEl = ctx.mount.querySelector('#rcTaskTagsWrap select');
        if (tagSelEl) { tagSelEl.setAttribute('aria-label', T('core.ui.tags.filterAria')); tagSelEl.title = T('knowledge.filter.tagsTitle'); }
        if (tagSelEl) tagSelEl.addEventListener('change', () => {
            state.tags = Array.from(tagSelEl.selectedOptions).map(o => o.value).filter(Boolean);
            reset(); sync(); load(ctx);
        });
        const sinceEl = ctx.mount.querySelector('#rcTaskSince');
        const untilEl = ctx.mount.querySelector('#rcTaskUntil');
        sinceEl.addEventListener('change', () => { state.since = sinceEl.value; reset(); sync(); load(ctx); });
        untilEl.addEventListener('change', () => { state.until = untilEl.value; reset(); sync(); load(ctx); });

        const hintBox = ctx.mount.querySelector('#rcTaskHint');
        if (hintBox && UI.hint) hintBox.appendChild(UI.hint(FILTER_HINT));

        ctx.mount.querySelector('#rcTaskOwners').addEventListener('click', (e) => {
            const b = e.target.closest('[data-owner]'); if (!b) return;
            const v = b.dataset.owner;
            state.owner = (!v || currentOwner() === v) ? '' : (v === selfOwner ? 'me' : v);
            reset(); sync(); load(ctx);
        });

        load(ctx);
    }

    function reset() { shown = {}; opened = {}; }

    function sync() {
        const p = new URLSearchParams();
        if (state.status !== 'open') p.set('status', state.status);
        if (state.category_id) p.set('category_id', state.category_id);
        if (state.tags.length) p.set('tags', state.tags.join(','));
        if (state.since) p.set('since', state.since);
        if (state.until) p.set('until', state.until);
        if (state.period && state.period !== 'all') p.set('period', state.period);
        if (!state.owner) p.set('owner', 'all');
        else if (state.owner !== 'me') p.set('owner', state.owner);
        const qs = p.toString();
        R.router.replace('/tasks' + (qs ? '?' + qs : ''));
    }

    function params(extra) {
        return Object.assign({
            status: state.status,
            category_id: state.category_id || undefined,
            tags: state.tags.length ? state.tags.join(',') : undefined,
            since: state.since || undefined,
            until: state.until || undefined,
            period: state.period && state.period !== 'all' ? state.period : undefined,
            owner: state.owner || undefined,
        }, extra);
    }

    // One bucket = one request. This way «Без дати» (a thousand-plus rows) does not eat
    // the limit of the overdue ones, and every bucket scrolls independently.
    async function load(ctx) {
        listEl.innerHTML = UI.skeletonList(6);
        try {
            // «Нові» (owner 2026-11-09): tasks Recall found and the owner has not looked at yet —
            // status `proposed`, for every owner and outside the filters: an inbox above the list.
            const inboxReq = state.status === 'open'
                ? R.api.actionItems({ status: 'proposed', limit: 200 }).catch(() => ({ action_items: [] }))
                : Promise.resolve({ action_items: [] });
            const [first, inboxRes] = await Promise.all([
                R.api.actionItems(params({ window: 'overdue', limit: bucketLimit('overdue') })), inboxReq]);
            if (!ctx.isCurrent()) return;
            inbox = inboxRes.action_items || [];
            windows = first.windows || {};
            owners = first.owners || [];
            renderStatusCounts(ctx, first.status_counts || {});
            renderDirections(ctx, first.category_counts || {});
            selfOwner = first.self_owner || selfOwner;
            const total = windows.all || 0;
            if (!total && !inbox.length) { renderOwners(ctx); await renderEmpty(ctx); return; }

            const rest = await Promise.all(BUCKETS.slice(1).map(b =>
                (b.lead === 0 && !opened[b.k])
                    ? Promise.resolve({ action_items: [] })     // a collapsed one is not fetched
                    : R.api.actionItems(params({ window: b.k, limit: bucketLimit(b.k) }))
                        .catch(() => ({ action_items: [] }))));
            if (!ctx.isCurrent()) return;

            const data = { overdue: first.action_items || [] };
            BUCKETS.slice(1).forEach((b, i) => { data[b.k] = rest[i].action_items || []; });

            renderOwners(ctx);
            listEl.innerHTML = inboxHTML() + BUCKETS.map(b => bucketHTML(b, data[b.k])).filter(Boolean).join('')
                || UI.empty(T('knowledge.tasks.nothing'), T('knowledge.tasks.nothingHint'), 'fa-clipboard-check');
            wire(ctx);
        } catch (err) {
            if (!ctx.isCurrent()) return;
            listEl.innerHTML = UI.error(err.message, { retry: true });
            UI.bindErrorRetry(listEl, () => load(ctx));
        }
    }

    function bucketLimit(k) {
        const b = BUCKETS.find(x => x.k === k);
        return shown[k] || Math.max(b ? b.lead : PAGE, 1);
    }

    function currentOwner() {
        return state.owner === 'me' ? selfOwner : state.owner;
    }

    function renderStatusCounts(ctx, counts) {
        ctx.mount.querySelectorAll('#rcTaskFilters .rc-chip').forEach(chip => {
            chip.querySelector('.rc-chip__n').textContent = counts[chip.dataset.s] || 0;
        });
    }

    function renderDirections(ctx, counts) {
        const box = ctx.mount.querySelector('#rcTaskDirs');
        if (!box) return;
        const list = (R.state.categories || {}).list || [];
        // A direction includes its projects, the same way the filter expands it.
        const count = (c) => (counts[c.id] || 0) + list
            .filter(p => p.parent_id === c.id)
            .reduce((n, p) => n + (counts[p.id] || 0), 0);
        const total = Object.values(counts).reduce((n, v) => n + v, 0);
        const chip = (value, name, n) =>
            `<button class="rc-chip${String(state.category_id) === String(value) ? ' is-active' : ''}" data-dir="${U.esc(value)}">${U.esc(name)} <span class="rc-chip__n">${n}</span></button>`;
        box.innerHTML = `<span class="rc-ownerrow__lbl rc-mono"><i class="fa-regular fa-folder"></i> ${T('knowledge.tasks.dir.label')}</span>`
            + chip('', T('core.ui.allCats'), total)
            + chip('none', T('core.ui.noCat'), counts.none || 0)
            + list.map(c => chip(c.id, c.name, count(c))).join('');
    }

    // Create a task by voice: listen -> recognize -> the owner checks the draft -> save.
    function openVoiceTask(ctx) {
        closeVoiceTask();
        const ov = U.el('div', { class: 'rc-modal-ov' });
        ov.innerHTML = '<div class="rc-modal rc-modal--wide rc-voice" role="dialog" aria-modal="true"></div>';
        const box = ov.firstChild;
        document.body.appendChild(ov);
        let timer = null;
        let listening = false;
        let closed = false;

        const stopTimer = () => { if (timer) clearInterval(timer); timer = null; };
        const onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); close(); } };
        document.addEventListener('keydown', onKey, true);

        function close() {
            if (closed) return;
            closed = true;
            stopTimer();
            document.removeEventListener('keydown', onKey, true);
            ov.remove();
            voiceClose = null;
            if (listening) R.api.taskVoiceCancel().catch(() => {});
        }
        voiceClose = close;

        function failed(err) {
            listening = false;
            stopTimer();
            box.innerHTML = `
                <div class="rc-modal__h">${T('knowledge.tasks.voice.create')}</div>
                <div class="rc-voice__err">${U.esc(errText(err))}</div>
                <div class="rc-modal__actions">
                    <button class="rc-btn rc-btn--sm" data-v="cancel">${T('core.cancel')}</button>
                    <button class="rc-btn rc-btn--sm" data-v="typed">${T('knowledge.tasks.voice.typed')}</button>
                    <button class="rc-btn rc-btn--sm rc-btn--primary" data-v="again">${T('knowledge.tasks.voice.again')}</button>
                </div>`;
            wireActions();
        }

        async function listen() {
            box.innerHTML = `
                <div class="rc-voice__mic"><i class="fa-solid fa-microphone"></i></div>
                <div class="rc-modal__h rc-voice__title">${T('knowledge.tasks.voice.listening')} <span class="rc-mono" id="rcVoiceClock">0:00</span></div>
                <p class="rc-voice__hint">${T('knowledge.tasks.voice.hint')}</p>
                <div class="rc-modal__actions">
                    <button class="rc-btn rc-btn--sm" data-v="cancel">${T('core.cancel')}</button>
                    <button class="rc-btn rc-btn--sm" data-v="typed">${T('knowledge.tasks.voice.typed')}</button>
                    <button class="rc-btn rc-btn--sm rc-btn--primary" data-v="done">${T('knowledge.tasks.voice.done')}</button>
                </div>`;
            wireActions();
            try {
                const res = await R.api.taskVoiceStart();
                if (closed) { R.api.taskVoiceCancel().catch(() => {}); return; }
                listening = true;
                const began = Date.now();
                timer = setInterval(() => {
                    const s = Math.floor((Date.now() - began) / 1000);
                    const clock = box.querySelector('#rcVoiceClock');
                    if (clock) clock.textContent = Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
                    if (s >= (res.max_seconds || 180)) finish();
                }, 500);
            } catch (err) { if (!closed) failed(err); }
        }

        async function finish() {
            if (!listening) return;
            listening = false;
            stopTimer();
            box.innerHTML = `
                <div class="rc-voice__mic is-busy"><i class="fa-solid fa-wand-magic-sparkles"></i></div>
                <p class="rc-voice__hint">${T('knowledge.tasks.voice.processing')}</p>`;
            try {
                const res = await R.api.taskVoiceStop();
                if (!closed) form(res.draft, res.heard);
            } catch (err) { if (!closed) failed(err); }
        }

        function form(draft, heard) {
            listening = false;
            stopTimer();
            box.innerHTML = `
                <div class="rc-modal__h">${T('knowledge.tasks.voice.check')}</div>
                ${draft.llm_failed ? `<div class="rc-voice__err">${T('knowledge.tasks.voice.llmFailed')}</div>` : ''}
                <label class="rc-field__label" for="rcVoiceText">${T('knowledge.tasks.voice.text')}</label>
                <textarea class="rc-textarea" id="rcVoiceText" rows="3" maxlength="500">${U.esc(draft.task || '')}</textarea>
                <div class="rc-voice__row">
                    <div>
                        <label class="rc-field__label" for="rcVoiceDir">${T('knowledge.tasks.dir.label')}</label>
                        <select class="rc-select" id="rcVoiceDir">${UI.catOptions(draft.category_id, { first: 'none', newOpt: false })}</select>
                    </div>
                    <div>
                        <label class="rc-field__label" for="rcVoiceDue">${T('knowledge.tasks.voice.due')}</label>
                        <input class="rc-input" type="date" id="rcVoiceDue" value="${U.esc(draft.due_date || '')}">
                    </div>
                </div>
                ${heard ? `<p class="rc-voice__heard">${U.esc(T('knowledge.tasks.voice.heard', { text: heard }))}</p>` : ''}
                <div class="rc-modal__err" id="rcVoiceErr"></div>
                <div class="rc-modal__actions">
                    <button class="rc-btn rc-btn--sm" data-v="cancel">${T('core.cancel')}</button>
                    ${heard ? `<button class="rc-btn rc-btn--sm" data-v="again">${T('knowledge.tasks.voice.again')}</button>` : ''}
                    <button class="rc-btn rc-btn--sm rc-btn--primary" data-v="save">${T('knowledge.tasks.voice.create')}</button>
                </div>`;
            wireActions();
            const text = box.querySelector('#rcVoiceText');
            text.focus();
            box.querySelector('[data-v="save"]').addEventListener('click', () => save(draft, heard));
        }

        async function save(draft, heard) {
            const task = box.querySelector('#rcVoiceText').value.trim();
            const err = box.querySelector('#rcVoiceErr');
            if (!task) { err.textContent = T('knowledge.tasks.voice.needText'); return; }
            const dir = box.querySelector('#rcVoiceDir').value;
            const button = box.querySelector('[data-v="save"]');
            button.disabled = true;
            try {
                const res = await R.api.taskCreate({
                    task,
                    category_id: dir ? Number(dir) : null,
                    due_date: box.querySelector('#rcVoiceDue').value || null,
                    due: draft.due || null,
                    transcript: heard || null,
                });
                close();
                // An undated task lands in a bucket that starts collapsed: open it to show the row.
                if (!res.due_date) { opened.no_date = true; shown.no_date = shown.no_date || PAGE; }
                await reloadAt(res.item_id, ctx);
                UI.toast(T('knowledge.tasks.voice.created'), 'success');
            } catch (e) {
                button.disabled = false;
                err.textContent = errText(e);
            }
        }

        function wireActions() {
            box.querySelectorAll('[data-v]').forEach(b => {
                const act = b.dataset.v;
                if (act === 'cancel') b.addEventListener('click', close);
                if (act === 'done') b.addEventListener('click', finish);
                if (act === 'again') b.addEventListener('click', listen);
                if (act === 'typed') b.addEventListener('click', () => {
                    if (listening) { listening = false; R.api.taskVoiceCancel().catch(() => {}); }
                    form({ task: '', category_id: null, due_date: null, due: null }, null);
                });
            });
        }

        listen();
    }

    function closeVoiceTask() { if (voiceClose) voiceClose(); }

    async function setDirection(id, select, ctx) {
        const before = select.dataset.current;
        const value = select.value;
        try {
            const res = await R.api.taskSetDirection(id, value ? Number(value) : null);
            await reloadAt(id, ctx);
            const name = value ? select.options[select.selectedIndex].textContent.replace(/^—\s*/, '') : T('core.ui.noCat');
            UI.toast(T('knowledge.tasks.dir.set', { name }), 'success', {
                actionLabel: T('knowledge.tasks.act.undo'),
                visibleMs: 12000,
                onAction: () => undoDirection(id, res.event_id, ctx),
            });
        } catch (err) {
            select.value = before;
            UI.toast(errText(err), 'error');
        }
    }

    async function undoDirection(id, eventId, ctx) {
        try {
            await R.api.undoActionEvent(eventId);
            await reloadAt(id, ctx);
            UI.toast(T('knowledge.tasks.dir.undone'), 'success');
        } catch (err) { UI.toast(errText(err), 'error'); }
    }

    // A decided proposal stays on screen with its undo button, so the list is not reloaded.
    function refreshStatusCounts(ctx) {
        R.api.actionItems(params({ limit: 1 }))
            .then(res => { if (ctx.isCurrent()) renderStatusCounts(ctx, res.status_counts || {}); })
            .catch(() => {});
    }

    function renderOwners(ctx) {
        const box = ctx.mount.querySelector('#rcTaskOwners');
        if (!box) return;
        if (!owners.length) { box.innerHTML = ''; return; }
        // We show the top 8 — beyond that is a tail of single tasks that only adds noise.
        const top = owners.slice(0, 8);
        const cur = currentOwner();
        const active = cur && !top.some(o => o.owner === cur)
            ? [owners.find(o => o.owner === cur) || { owner: cur, n: 0 }] : [];
        box.innerHTML = `<span class="rc-ownerrow__lbl rc-mono"><i class="fa-regular fa-user"></i> ${T('knowledge.tasks.owner')}</span>`
            + `<button class="rc-chip${state.owner ? '' : ' is-active'}" data-owner="">${T('knowledge.tasks.ownerAll')}</button>`
            + top.concat(active).map(o =>
                `<button class="rc-chip${cur === o.owner ? ' is-active' : ''}" data-owner="${U.esc(o.owner)}">${U.esc(o.owner)} <span class="rc-chip__n">${o.n}</span></button>`
            ).join('');
    }

    function inboxHTML() {
        if (!inbox.length) return '';
        const b = { k: 'new', label: T('knowledge.tasks.bucket.new'), tone: 'accent', lead: inbox.length };
        return `<section class="rc-bucket rc-bucket--new">
            <div class="rc-bucket__head">
                <span class="rc-bucket__name" data-tone="accent"><i class="fa-solid fa-inbox"></i> ${b.label}</span>
                <span class="rc-bucket__n rc-mono">${inbox.length}</span>
            </div>
            <p class="rc-bucket__hint">${T('knowledge.tasks.bucket.newHint')}</p>
            <div class="rc-list rc-bucket__list">${inbox.map(a => taskHTML(a, b)).join('')}</div></section>`;
    }

    function bucketHTML(b, rows) {
        const n = windows[b.k] || 0;
        if (!n) return '';
        const isOpen = b.lead > 0 || opened[b.k];
        const head = `<div class="rc-bucket__head" data-bucket="${b.k}">
                <span class="rc-bucket__caret"><i class="fa-solid fa-chevron-${isOpen ? 'down' : 'right'}"></i></span>
                <span class="rc-bucket__name" data-tone="${b.tone}">${state.period === 'today' && b.k === 'soon' ? T('knowledge.tasks.bucket.today') : b.label}</span>
                <span class="rc-bucket__n rc-mono">${n}</span>
            </div>`;
        if (!isOpen) return `<section class="rc-bucket is-collapsed">${head}</section>`;
        const more = rows.length < n
            ? `<div class="rc-bucket__more"><button class="rc-btn rc-btn--sm" data-more="${b.k}">${T('knowledge.tasks.showMore', { count: Math.min(PAGE, n - rows.length), left: n - rows.length })}</button></div>`
            : '';
        return `<section class="rc-bucket">${head}
            <div class="rc-list rc-bucket__list">${rows.map(a => taskHTML(a, b)).join('')}</div>${more}</section>`;
    }

    function taskHTML(a, bucket) {
        // A joint task is linked to the archive owner, but the row should still name everyone.
        // owner_display: Telegram handles of a task turned into the people's names.
        const owner = a.owner_display
            || (JOINT_OWNER.test(a.owner_name || '') ? a.owner_name : (a.owner_canonical || a.owner_name));
        // Source label. For a call it is the record title, for a conversation —
        // the CHAT and the author of the line: source_name in TG is glued from the text of the
        // message itself, so it would repeat the task text instead of
        // saying where to write.
        const label = (a.source_type === 'telegram' && a.tg_chat_title)
            ? a.tg_chat_title + (a.tg_sender ? ' · ' + a.tg_sender : '')
            : (a.source_name || ('#' + a.transcription_id));
        const src = a.transcription_id
            ? `<a class="rc-task__src" href="/transcript/${U.slug(a.transcription_id, a.source_name)}">${U.esc(label)}</a>`
            : '';
        // Date: the closer/deeper overdue, the louder. The precision from Track 1
        // is shown only when the date is NOT a day — otherwise "до 27.07" would lie about
        // precision where the original said "somewhere in August".
        const prec = U.DUE_PRECISION[a.due_precision];
        const movable = MOVABLE.includes(a.status);
        const tone = a.due_date ? bucket.tone : 'muted';
        let dueInner = '';
        if (a.due_date) {
            dueInner = `<span class="rc-task__due-rel">${U.esc(dueRel(a, movable))}</span>
                     <span class="rc-task__due-abs rc-mono">${T('knowledge.tasks.due.plan', { date: U.esc(U.fmtDueDate(a.due_date)) })}</span>
                     ${prec ? `<span class="rc-task__due-prec">≈ ${U.esc(prec)}</span>` : ''}
                     ${a.original_due_date ? `<span class="rc-task__due-moved">${T('knowledge.tasks.due.moved', { date: U.esc(shortDate(a.original_due_date)) })}</span>` : ''}`;
        } else if (a.due) {
            // A raw phrase without a recognized date — better to show as is than stay silent.
            dueInner = `<span class="rc-task__due-rel">${U.esc(a.due)}</span>`;
        }
        if (!a.due_date && movable) {
            dueInner += `<span class="rc-task__due-add"><i class="fa-regular fa-calendar"></i> ${T('knowledge.tasks.due.add')}</span>`;
        }
        const dueTitle = U.esc(a.due || '');
        const due = movable
            ? `<button type="button" class="rc-task__due rc-task__due--edit" data-tone="${tone}" data-due-edit data-due="${U.esc(a.due_date || '')}" title="${dueTitle}" aria-label="${T('knowledge.tasks.due.change')}">${dueInner}</button>`
            : `<span class="rc-task__due" data-tone="${tone}" title="${dueTitle}">${dueInner}</span>`;
        // The pill only on exceptions. The default 'open' is not shown at all.
        const flags = [
            a.status === 'stale' ? '<span class="rc-task__flag" data-s="stale">' + T('knowledge.tasks.flag.stale') + '</span>' : '',
            a.status === 'done' ? '<span class="rc-task__flag" data-s="done">' + T('knowledge.tasks.flag.done') + '</span>' : '',
            a.status === 'cancelled' ? '<span class="rc-task__flag" data-s="cancelled">' + T('knowledge.tasks.flag.cancelled') + '</span>' : '',
            a.status === 'proposed' ? '<span class="rc-task__flag" data-s="proposed">' + T('knowledge.tasks.flag.proposed') + '</span>' : '',
            a.status === 'expired' ? '<span class="rc-task__flag" data-s="expired">' + T('knowledge.tasks.flag.expired') + '</span>' : '',
            a.status === 'rejected' ? '<span class="rc-task__flag" data-s="rejected">' + T('knowledge.tasks.flag.rejected') + '</span>' : '',
            a.status === 'legacy' ? '<span class="rc-task__flag" data-s="legacy">' + T('knowledge.tasks.flag.legacy') + '</span>' : '',
            a.dup_of ? '<span class="rc-task__flag" data-s="dup">' + T('knowledge.tasks.flag.dup') + '</span>' : '',
        ].filter(Boolean).join('');
        const decision = APPROVE_FROM.includes(a.status);

        // We label the meeting date explicitly: without a label it is in the same format
        // as the deadline in the rail on the left, and the row read as "two dates, both deadlines".
        const metaBits = [
            decision && FOR_WHOM[a.for_whom] ? `<span class="rc-task__forwhom">${U.esc(FOR_WHOM[a.for_whom])}</span>` : '',
            decision && IMPORTANCE[a.importance] ? `<span class="rc-task__imp" data-imp="${U.esc(a.importance)}">${U.esc(IMPORTANCE[a.importance])}</span>` : '',
            `<select class="rc-task__dir${a.category_id ? '' : ' is-none'}" data-task-dir data-current="${U.esc(a.category_id || '')}" aria-label="${U.esc(T('knowledge.tasks.dir.label'))}">${UI.catOptions(a.category_id, { first: 'none', newOpt: false })}</select>`,
            owner ? `<span class="rc-task__owner">${U.esc(owner)}</span>` : '',
            src,
            a.meeting_date ? `<span class="rc-mono">${T('knowledge.tasks.fromDate', { date: U.esc(U.fmtDueDate(a.meeting_date)) })}</span>` : '',
        ].filter(Boolean).join('<span class="sep">·</span>');

        return `<div class="rc-task" data-id="${a.id}">
            ${due}
            <div class="rc-task__body">
                <div class="rc-task__text">${U.esc(a.task)}${flags}</div>
                <div class="rc-rec__meta">${metaBits}</div>
            </div>
            <div class="rc-task__acts">${decision ? decisionActs(a) : statusActs(a)}</div>
        </div>`;
    }

    function dueRel(a, movable) {
        const n = U.daysUntil(a.due_date);
        if (movable && n < 0) return T('knowledge.tasks.due.overdue', { count: -n });
        if (n > 1) return T('knowledge.tasks.due.in', { count: n });
        return U.fmtDue(a.due_date);
    }

    function shortDate(iso) {
        const year = iso.slice(0, 4) === String(new Date().getFullYear()) ? '' : '.' + iso.slice(0, 4);
        return iso.slice(8, 10) + '.' + iso.slice(5, 7) + year;
    }

    function isoOf(d) {
        return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
    }

    function closeDuePicker() {
        if (duePicker) duePicker();
        duePicker = null;
    }

    // The month grid is hand-built: a native date input fires `change` on every typed
    // segment, so saving on `change` could store a half-entered date.
    function openDuePicker(btn, row, ctx) {
        closeDuePicker();
        const current = btn.dataset.due;
        const now = new Date();
        const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
        const start = current ? new Date(current + 'T00:00:00') : today;
        let year = start.getFullYear(), month = start.getMonth();
        const el = document.createElement('div');
        el.className = 'rc-duepick';
        el.setAttribute('role', 'dialog');
        el.setAttribute('aria-label', T('knowledge.tasks.due.change'));

        const draw = () => {
            const first = new Date(year, month, 1);
            const blanks = (first.getDay() + 6) % 7;     // the week starts on Monday
            const days = new Date(year, month + 1, 0).getDate();
            const title = new Intl.DateTimeFormat(document.documentElement.lang || undefined,
                { month: 'long', year: 'numeric' }).format(first);
            let cells = '<span></span>'.repeat(blanks);
            for (let d = 1; d <= days; d++) {
                const iso = isoOf(new Date(year, month, d));
                const cls = (iso === isoOf(today) ? ' is-today' : '') + (iso === current ? ' is-current' : '');
                cells += `<button type="button" class="rc-duepick__day${cls}" data-date="${iso}">${d}</button>`;
            }
            const quick = [[1, 'tomorrow'], [2, 'dayAfter'], [7, 'week']].map(([n, k]) =>
                `<button type="button" class="rc-btn rc-btn--sm" data-date="${isoOf(new Date(today.getFullYear(), today.getMonth(), today.getDate() + n))}">${T('knowledge.tasks.due.' + k)}</button>`).join('');
            const wd = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'].map(k => `<span>${T('core.wd.' + k)}</span>`).join('');
            el.innerHTML = `<div class="rc-duepick__quick">${quick}</div>
                <div class="rc-duepick__head">
                    <button type="button" class="rc-iconbtn" data-shift="-1" aria-label="${T('knowledge.tasks.due.prevMonth')}"><i class="fa-solid fa-chevron-left"></i></button>
                    <span class="rc-duepick__title">${U.esc(title)}</span>
                    <button type="button" class="rc-iconbtn" data-shift="1" aria-label="${T('knowledge.tasks.due.nextMonth')}"><i class="fa-solid fa-chevron-right"></i></button>
                </div>
                <div class="rc-duepick__grid rc-duepick__wd">${wd}</div>
                <div class="rc-duepick__grid">${cells}</div>`;
        };
        draw();
        document.body.appendChild(el);

        const r = btn.getBoundingClientRect();
        const m = 8;
        el.style.left = Math.max(m, Math.min(r.left, window.innerWidth - el.offsetWidth - m)) + 'px';
        const below = r.bottom + 4;
        el.style.top = (below + el.offsetHeight + m <= window.innerHeight
            ? below : Math.max(m, r.top - el.offsetHeight - 4)) + 'px';

        el.addEventListener('click', (e) => {
            const shift = e.target.closest('[data-shift]');
            if (shift) {
                const next = new Date(year, month + Number(shift.dataset.shift), 1);
                year = next.getFullYear(); month = next.getMonth();
                draw();
                return;
            }
            const pick = e.target.closest('[data-date]');
            if (!pick) return;
            closeDuePicker();
            if (pick.dataset.date !== current) moveDue(row.dataset.id, pick.dataset.date, ctx);
        });
        const onDown = (e) => { if (!el.contains(e.target)) closeDuePicker(); };
        const onKey = (e) => { if (e.key === 'Escape') { closeDuePicker(); btn.focus(); } };
        const onScroll = (e) => { if (!el.contains(e.target)) closeDuePicker(); };
        document.addEventListener('pointerdown', onDown, true);
        document.addEventListener('keydown', onKey);
        window.addEventListener('scroll', onScroll, true);
        duePicker = () => {
            el.remove();
            document.removeEventListener('pointerdown', onDown, true);
            document.removeEventListener('keydown', onKey);
            window.removeEventListener('scroll', onScroll, true);
        };
    }

    async function moveDue(id, iso, ctx) {
        try {
            const res = await R.api.taskMoveDue(id, iso);
            await reloadAt(id, ctx);
            UI.toast(T('knowledge.tasks.due.movedTo', { date: U.fmtDueDate(iso) }), 'success', {
                actionLabel: T('knowledge.tasks.act.undo'),
                visibleMs: 12000,
                onAction: () => undoMove(id, res.event_id, ctx),
            });
        } catch (err) { UI.toast(errText(err), 'error'); }
    }

    async function undoMove(id, eventId, ctx) {
        try {
            await R.api.undoActionEvent(eventId);
            await reloadAt(id, ctx);
            UI.toast(T('knowledge.tasks.due.undone'), 'success');
        } catch (err) { UI.toast(errText(err), 'error'); }
    }

    // The row may have changed bucket, so point at it after the list is rebuilt.
    async function reloadAt(id, ctx) {
        if (R.shell && R.shell.loadCounts) R.shell.loadCounts();
        if (!ctx.isCurrent()) return;
        await load(ctx);
        if (!ctx.isCurrent()) return;
        const row = listEl.querySelector(`.rc-task[data-id="${id}"]`);
        if (row) {
            row.classList.add('is-target');
            row.scrollIntoView({ block: 'center' });
        }
    }

    // Yes / No on a proposal row; a press swaps them for a one-step undo.
    function decisionActs(a) {
        return `<button class="rc-btn rc-btn--sm rc-btn--primary" data-decide="approve">${T('knowledge.tasks.act.yes')}</button>`
            + (REJECT_FROM.includes(a.status)
                ? `<button class="rc-btn rc-btn--sm" data-decide="reject">${T('knowledge.tasks.act.no')}</button>` : '');
    }

    function statusActs(a) {
        return `
                ${a.status !== 'done' ? `<button class="rc-iconbtn" data-act="done" title="${T('knowledge.tasks.act.done')}" aria-label="${T('knowledge.tasks.act.doneAria')}"><i class="fa-solid fa-check"></i></button>` : ''}
                ${a.status !== 'open' ? `<button class="rc-iconbtn" data-act="open" title="${T('knowledge.tasks.act.reopen')}" aria-label="${T('knowledge.tasks.act.reopen')}"><i class="fa-solid fa-rotate-left"></i></button>` : ''}
                ${a.status !== 'cancelled' ? `<button class="rc-iconbtn" data-act="cancelled" title="${T('knowledge.tasks.act.cancel')}" aria-label="${T('knowledge.tasks.act.cancelAria')}"><i class="fa-solid fa-xmark"></i></button>` : ''}`;
    }

    function wireDecision(row, ctx) {
        const acts = row.querySelector('.rc-task__acts');
        acts.addEventListener('click', async (e) => {
            const btn = e.target.closest('[data-decide], [data-undo]'); if (!btn) return;
            e.stopPropagation();
            acts.querySelectorAll('button').forEach(b => { b.disabled = true; });
            const id = row.dataset.id;
            try {
                if (btn.dataset.decide) {
                    const res = await R.api.taskDecide(id, btn.dataset.decide);
                    refreshStatusCounts(ctx);
                    row.classList.add('is-decided');
                    acts.innerHTML = `<span class="rc-task__decided rc-mono">${T(btn.dataset.decide === 'approve' ? 'knowledge.tasks.decided.approved' : 'knowledge.tasks.decided.rejected')}</span>`
                        + `<button class="rc-btn rc-btn--sm" data-undo="${U.esc(res.event_id)}">${T('knowledge.tasks.act.undo')}</button>`;
                } else {
                    const res = await R.api.undoActionEvent(btn.dataset.undo);
                    refreshStatusCounts(ctx);
                    row.classList.remove('is-decided');
                    acts.innerHTML = decisionActs({ status: res.status });
                }
                if (R.shell && R.shell.loadCounts) R.shell.loadCounts();
                const box = row.closest('.rc-bucket--new');
                if (box) {
                    const n = box.querySelector('.rc-bucket__n');
                    if (n) n.textContent = box.querySelectorAll('.rc-task:not(.is-decided)').length;
                }
            } catch (err) {
                UI.toast(errText(err), 'error');
                acts.querySelectorAll('button').forEach(b => { b.disabled = false; });
            }
        });
    }

    function wire(ctx) {
        listEl.querySelectorAll('.rc-bucket__head[data-bucket]').forEach(h => {
            h.addEventListener('click', () => {
                const k = h.dataset.bucket;
                const b = BUCKETS.find(x => x.k === k);
                // Expanding a bucket with lead>0 makes no sense — it is already open.
                if (b && b.lead > 0) return;
                opened[k] = !opened[k];
                if (opened[k] && !shown[k]) shown[k] = PAGE;
                load(ctx);
            });
        });
        listEl.querySelectorAll('[data-more]').forEach(btn => {
            btn.addEventListener('click', () => {
                const k = btn.dataset.more;
                shown[k] = bucketLimit(k) + PAGE;
                btn.disabled = true;
                btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> ' + T('knowledge.tasks.loading');
                load(ctx);
            });
        });
        listEl.querySelectorAll('.rc-task[data-id]').forEach(row => {
            if (row.querySelector('[data-decide]')) wireDecision(row, ctx);
            const dirSel = row.querySelector('[data-task-dir]');
            if (dirSel) dirSel.addEventListener('change', () => setDirection(row.dataset.id, dirSel, ctx));
            const dueBtn = row.querySelector('[data-due-edit]');
            if (dueBtn) dueBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                openDuePicker(dueBtn, row, ctx);
            });
            row.querySelectorAll('[data-act]').forEach(btn => {
                btn.addEventListener('click', async (e) => {
                    e.stopPropagation();
                    const id = row.dataset.id, newStatus = btn.dataset.act;
                    try {
                        await R.api.setActionStatus(id, newStatus);
                        UI.toast(T('knowledge.tasks.statusUpdated'), 'success');
                        load(ctx);
                        R.shell.loadCounts();
                    } catch (err) { UI.toast(err.message, 'error'); }
                });
            });
        });
    }

    // T5.5: three different empty states instead of one message that masks
    // "the archive is empty" as "everything is done".
    //   1. narrowed filter/status → "widen the filter"
    //   2. default + an archive without records → CTA to add the first record
    //   3. default + records exist → truly "everything under control"
    function filterExplain() {
        const bits = [];
        if (state.category_id && UI.catPath) { const p = UI.catPath(Number(state.category_id)); if (p) bits.push(T('knowledge.filter.inCat', { path: p })); }
        if (state.tags.length) bits.push(T('knowledge.filter.withTags', { tags: state.tags.join(', ') }));
        if (state.since || state.until) bits.push(T('knowledge.filter.period', { from: state.since || '…', to: state.until || '…' }));
        if (!bits.length) return null;
        return T('knowledge.tasks.explain', { bits: bits.join(' ') });
    }

    async function renderEmpty(ctx) {
        const narrowed = !!(state.category_id || state.tags.length || state.since || state.until || state.owner || (state.period && state.period !== 'all'));
        const nonDefaultStatus = state.status !== 'open';
        if (narrowed || nonDefaultStatus) {
            listEl.innerHTML = UI.empty(T('knowledge.tasks.none'),
                filterExplain() || T('knowledge.tasks.noneFiltered'), 'fa-clipboard-check');
            return;
        }
        let hasRecords = true;
        try {
            const s = R.state.stats || await R.api.stats();
            if (ctx.isCurrent()) R.state.stats = s;
            hasRecords = !!(s && s.transcriptions && s.transcriptions.total > 0);
        } catch (_) { /* stats unavailable — do not block, show the neutral state "усе під контролем" */ }
        if (!ctx.isCurrent()) return;
        if (!hasRecords) {
            const actions = [
                { label: T('knowledge.tasks.uploadAudio'), icon: 'fa-upload', href: '/upload', primary: true },
                { label: T('knowledge.tasks.recordCall'), icon: 'fa-microphone', href: '/record' },
            ];
            listEl.innerHTML = UI.empty(T('knowledge.tasks.emptyArchive'),
                T('knowledge.tasks.emptyArchiveHint'), 'fa-box-open', actions);
        } else {
            listEl.innerHTML = UI.empty(T('knowledge.tasks.allClear'),
                T('knowledge.tasks.allClearHint'), 'fa-clipboard-check');
        }
    }

    R.views.tasks = {
        render,
        destroy() { closeDuePicker(); closeVoiceTask(); listEl = null; cats = null; state = null; inbox = []; shown = {}; opened = {}; windows = {}; owners = []; },
    };
})();
