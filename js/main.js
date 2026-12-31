/* ==========================================================================
   RAVINDRA VALAND — PERSONAL BRAND & PUBLICATIONS PLATFORM
   Theme toggle, navigation, scroll reveals, publications loader,
   Markdown article renderer, live GitHub stats, and contact form.
   ========================================================================== */

(function () {
    'use strict';

    const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    function escapeHTML(str) {
        const div = document.createElement('div');
        div.textContent = String(str ?? '');
        return div.innerHTML;
    }

    function showToast(message) {
        const toast = document.getElementById('toast');
        if (!toast) return;
        toast.textContent = message;
        toast.classList.add('show');
        clearTimeout(showToast._timer);
        showToast._timer = setTimeout(() => toast.classList.remove('show'), 3600);
    }

    function formatDate(isoDate) {
        if (!isoDate) return '';
        const date = new Date(isoDate + 'T00:00:00');
        if (Number.isNaN(date.getTime())) return isoDate;
        return date.toLocaleDateString('en-US', { year: 'numeric', month: 'short', day: 'numeric' });
    }

    /* ---------------- Theme Toggle ---------------- */
    function initTheme() {
        const toggle = document.getElementById('theme-toggle');
        const icon = document.getElementById('theme-icon');
        if (!toggle || !icon) return;

        function applyTheme(theme) {
            document.documentElement.setAttribute('data-theme', theme);
            localStorage.setItem('rv-theme', theme);
            icon.className = theme === 'dark' ? 'fas fa-sun' : 'fas fa-moon';
            const metaTheme = document.querySelector('meta[name="theme-color"]');
            if (metaTheme) metaTheme.setAttribute('content', theme === 'dark' ? '#090d16' : '#fafafa');
        }

        const current = document.documentElement.getAttribute('data-theme') || 'light';
        applyTheme(current);

        toggle.addEventListener('click', () => {
            const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
            applyTheme(next);
        });
    }

    /* ---------------- Mobile Menu & Smooth Nav ---------------- */
    function initNavigation() {
        const menuBtn = document.getElementById('mobile-menu-btn');
        const navLinks = document.getElementById('nav-links');

        if (menuBtn && navLinks) {
            menuBtn.addEventListener('click', () => {
                const isOpen = navLinks.classList.toggle('open');
                menuBtn.setAttribute('aria-expanded', String(isOpen));
            });

            navLinks.querySelectorAll('a').forEach(link => {
                link.addEventListener('click', () => {
                    navLinks.classList.remove('open');
                    menuBtn.setAttribute('aria-expanded', 'false');
                });
            });

            document.addEventListener('keydown', (e) => {
                if (e.key === 'Escape' && navLinks.classList.contains('open')) {
                    navLinks.classList.remove('open');
                    menuBtn.setAttribute('aria-expanded', 'false');
                }
            });
        }
    }

    /* ---------------- Scroll Reveal ---------------- */
    function initScrollReveal() {
        const items = document.querySelectorAll('.reveal');
        if (!items.length) return;
        if (prefersReducedMotion || !('IntersectionObserver' in window)) {
            items.forEach(el => el.classList.add('visible'));
            return;
        }
        const observer = new IntersectionObserver((entries) => {
            entries.forEach(entry => {
                if (entry.isIntersecting) {
                    entry.target.classList.add('visible');
                    observer.unobserve(entry.target);
                }
            });
        }, { threshold: 0.08, rootMargin: '0px 0px -40px 0px' });

        items.forEach(el => observer.observe(el));
    }

    /* ---------------- Publications & Articles ---------------- */
    async function fetchJSONArray(url) {
        const res = await fetch(url);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        return Array.isArray(data) ? data : [];
    }

    function buildArticleCardHTML(item, baseFolder = 'articles') {
        const isExternal = Boolean(item.externalUrl);
        const href = isExternal
            ? escapeHTML(item.externalUrl)
            : `${baseFolder}/${encodeURIComponent(item.slug)}.html`;
        const targetAttrs = isExternal ? 'target="_blank" rel="noopener noreferrer"' : '';
        const actionLabel = isExternal ? 'Read Publication' : 'Read Article';
        const actionIcon = isExternal ? 'fa-arrow-up-right-from-square' : 'fa-arrow-right';
        const tagsHTML = (item.tags || []).slice(0, 3)
            .map(tag => `<span class="tag">${escapeHTML(tag)}</span>`)
            .join('');
        const thumbHTML = item.coverImage
            ? `<a href="${href}" ${targetAttrs}><img src="${escapeHTML(item.coverImage)}" alt="${escapeHTML(item.title)}" class="article-card-thumb" loading="lazy" width="640" height="360"></a>`
            : '';

        return `
            <article class="article-card">
                <div>
                    ${thumbHTML}
                    <div class="article-meta-row">
                        <span class="article-type-badge">${escapeHTML(item.type || 'Article')}</span>
                        <span>${escapeHTML(formatDate(item.date))}${item.readingTime ? ' · ' + escapeHTML(item.readingTime) : ''}</span>
                    </div>
                    <h3 class="article-card-title">
                        <a href="${href}" ${targetAttrs}>${escapeHTML(item.title)}</a>
                    </h3>
                    <p class="article-card-excerpt">${escapeHTML(item.excerpt)}</p>
                </div>
                <div class="article-card-footer">
                    <div class="tag-list">${tagsHTML}</div>
                    <a href="${href}" ${targetAttrs} class="read-more-link">
                        <span>${actionLabel}</span>
                        <i class="fas ${actionIcon}" aria-hidden="true"></i>
                    </a>
                </div>
            </article>
        `;
    }

    async function initHomeWriting() {
        const grid = document.getElementById('featured-writing-grid');
        if (!grid) return;

        try {
            const items = await fetchJSONArray('data/publications.json');
            const featured = items.filter(i => i.featured === true);
            const pool = featured.length ? featured : items.slice(0, 6);
            let activeFilter = 'all';

            function render() {
                const filtered = (activeFilter === 'all'
                    ? pool
                    : items.filter(i => i.type === activeFilter)).slice(0, 6);

                if (!filtered.length) {
                    grid.innerHTML = '<div class="empty-state">No entries found in this category yet.</div>';
                    return;
                }
                grid.innerHTML = filtered.map(item => buildArticleCardHTML(item, 'articles')).join('');
            }

            render();

            const filterBar = document.getElementById('home-writing-filters');
            if (filterBar) {
                filterBar.querySelectorAll('.filter-btn').forEach(btn => {
                    btn.addEventListener('click', () => {
                        filterBar.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
                        btn.classList.add('active');
                        activeFilter = btn.dataset.filter || 'all';
                        render();
                    });
                });
            }
        } catch (err) {
            console.error('Failed to load publications:', err);
            grid.innerHTML = '<div class="empty-state">Unable to load articles right now.</div>';
        }
    }

    async function initPaginatedCollection({ listId, paginationId, searchId, filterBarId, jsonUrl, baseFolder }) {
        const list = document.getElementById(listId);
        if (!list) return;

        const paginationEl = document.getElementById(paginationId);
        const pageSize = 12;

        try {
            const items = await fetchJSONArray(jsonUrl);
            items.sort((a, b) => new Date(b.date) - new Date(a.date));

            let activeFilter = 'all';
            let query = '';
            let visibleCount = pageSize;

            function render() {
                const q = query.trim().toLowerCase();
                const filtered = items.filter(item => {
                    const matchesType = activeFilter === 'all' || item.type === activeFilter;
                    if (!matchesType) return false;
                    if (!q) return true;
                    const haystack = [
                        item.title,
                        item.excerpt,
                        item.type,
                        item.source || '',
                        ...(item.tags || [])
                    ].join(' ').toLowerCase();
                    return haystack.includes(q);
                });

                if (!filtered.length) {
                    list.innerHTML = '<div class="empty-state">No entries match your search or filter.</div>';
                    if (paginationEl) paginationEl.innerHTML = '';
                    return;
                }

                const slice = filtered.slice(0, visibleCount);
                list.innerHTML = slice.map(item => buildArticleCardHTML(item, baseFolder)).join('');

                if (paginationEl) {
                    if (visibleCount < filtered.length) {
                        const remaining = filtered.length - visibleCount;
                        paginationEl.innerHTML = `<button type="button" class="btn btn-secondary" id="load-more-btn">Load More (${remaining} remaining)</button>`;
                        document.getElementById('load-more-btn').addEventListener('click', () => {
                            visibleCount += pageSize;
                            render();
                        });
                    } else {
                        paginationEl.innerHTML = `<span class="meta-label">Showing all ${filtered.length} entries</span>`;
                    }
                }
            }

            render();

            const filterBar = filterBarId ? document.getElementById(filterBarId) : null;
            if (filterBar) {
                filterBar.querySelectorAll('.filter-btn').forEach(btn => {
                    btn.addEventListener('click', () => {
                        filterBar.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
                        btn.classList.add('active');
                        activeFilter = btn.dataset.filter || 'all';
                        visibleCount = pageSize;
                        render();
                    });
                });
            }

            const searchInput = searchId ? document.getElementById(searchId) : null;
            if (searchInput) {
                searchInput.addEventListener('input', (e) => {
                    query = e.target.value;
                    visibleCount = pageSize;
                    render();
                });
            }
        } catch (err) {
            console.error(`Failed to load ${jsonUrl}:`, err);
            list.innerHTML = '<div class="empty-state">Unable to load publications index.</div>';
        }
    }

    function initReadingUX() {
        const bar = document.getElementById('reading-progress');
        if (bar) {
            const update = () => {
                const docH = document.documentElement.scrollHeight - window.innerHeight;
                const pct = docH > 0 ? Math.min(100, Math.max(0, (window.scrollY / docH) * 100)) : 0;
                bar.style.width = pct + '%';
            };
            window.addEventListener('scroll', update, { passive: true });
            update();
        }

        document.querySelectorAll('.copy-code-btn').forEach(btn => {
            btn.addEventListener('click', async () => {
                const code = btn.parentElement?.querySelector('code')?.textContent || '';
                try {
                    await navigator.clipboard.writeText(code);
                    btn.textContent = 'Copied';
                    setTimeout(() => { btn.textContent = 'Copy'; }, 1600);
                } catch {
                    showToast('Copy failed');
                }
            });
        });
    }

    /* ---------------- Lightweight Safe Markdown Parser ---------------- */
    function renderInlineMarkdown(text) {
        let out = escapeHTML(text);
        out = out.replace(/`([^`]+)`/g, '<code>$1</code>');
        out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
        out = out.replace(/\*([^*]+)\*/g, '<em>$1</em>');
        out = out.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (_, alt, src) => {
            const safeSrc = src.startsWith('http://') || src.startsWith('https://') || src.startsWith('assets/')
                ? src
                : '';
            if (!safeSrc) return '';
            return `<img src="${safeSrc}" alt="${alt}" loading="lazy">`;
        });
        out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
        return out;
    }

    function parseMarkdown(md) {
        const lines = md.replace(/\r\n/g, '\n').split('\n');
        const html = [];
        let inCodeBlock = false;
        let codeLines = [];
        let listType = null; // 'ul' | 'ol'
        let tableRows = [];
        let paragraph = [];

        function flushParagraph() {
            if (paragraph.length) {
                const joined = paragraph.join(' ');
                const imgOnly = joined.match(/^!\[([^\]]*)\]\(([^)\s]+)\)$/);
                if (imgOnly) {
                    const alt = escapeHTML(imgOnly[1]);
                    const src = imgOnly[2];
                    if (src.startsWith('http://') || src.startsWith('https://') || src.startsWith('assets/')) {
                        html.push(`<figure><img src="${escapeHTML(src)}" alt="${alt}" loading="lazy">${alt ? `<figcaption>${alt}</figcaption>` : ''}</figure>`);
                    }
                } else {
                    html.push(`<p>${renderInlineMarkdown(joined)}</p>`);
                }
                paragraph = [];
            }
        }

        function closeList() {
            if (listType) {
                html.push(`</${listType}>`);
                listType = null;
            }
        }

        function flushTable() {
            if (!tableRows.length) return;
            const parsed = tableRows.map(r => r.replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim()));
            const header = parsed[0];
            const body = parsed.slice(1).filter(row => !row.every(cell => /^:?-{2,}:?$/.test(cell)));
            let t = '<table><thead><tr>' + header.map(h => `<th>${renderInlineMarkdown(h)}</th>`).join('') + '</tr></thead>';
            if (body.length) {
                t += '<tbody>' + body.map(row => '<tr>' + row.map(c => `<td>${renderInlineMarkdown(c)}</td>`).join('') + '</tr>').join('') + '</tbody>';
            }
            t += '</table>';
            html.push(t);
            tableRows = [];
        }

        for (const line of lines) {
            if (line.trim().startsWith('```')) {
                flushParagraph();
                closeList();
                flushTable();
                if (!inCodeBlock) {
                    inCodeBlock = true;
                    codeLines = [];
                } else {
                    html.push(`<pre><code>${escapeHTML(codeLines.join('\n'))}</code></pre>`);
                    inCodeBlock = false;
                }
                continue;
            }

            if (inCodeBlock) {
                codeLines.push(line);
                continue;
            }

            const trimmed = line.trim();

            if (!trimmed) {
                flushParagraph();
                closeList();
                flushTable();
                continue;
            }

            if (/^---+$/.test(trimmed)) {
                flushParagraph();
                closeList();
                flushTable();
                html.push('<hr>');
                continue;
            }

            if (trimmed.startsWith('|') && trimmed.endsWith('|')) {
                flushParagraph();
                closeList();
                tableRows.push(trimmed);
                continue;
            } else {
                flushTable();
            }

            if (trimmed.startsWith('# ')) {
                flushParagraph();
                closeList();
                // Skip duplicate top-level H1 since article-header already renders it
                continue;
            }

            if (trimmed.startsWith('### ')) {
                flushParagraph();
                closeList();
                html.push(`<h3>${renderInlineMarkdown(trimmed.slice(4))}</h3>`);
                continue;
            }

            if (trimmed.startsWith('## ')) {
                flushParagraph();
                closeList();
                html.push(`<h2>${renderInlineMarkdown(trimmed.slice(3))}</h2>`);
                continue;
            }

            if (trimmed.startsWith('> ')) {
                flushParagraph();
                closeList();
                html.push(`<blockquote><p>${renderInlineMarkdown(trimmed.slice(2))}</p></blockquote>`);
                continue;
            }

            const ulMatch = trimmed.match(/^[-*]\s+(.+)$/);
            if (ulMatch) {
                flushParagraph();
                if (listType && listType !== 'ul') closeList();
                if (!listType) {
                    listType = 'ul';
                    html.push('<ul>');
                }
                html.push(`<li>${renderInlineMarkdown(ulMatch[1])}</li>`);
                continue;
            }

            const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);
            if (olMatch) {
                flushParagraph();
                if (listType && listType !== 'ol') closeList();
                if (!listType) {
                    listType = 'ol';
                    html.push('<ol>');
                }
                html.push(`<li>${renderInlineMarkdown(olMatch[1])}</li>`);
                continue;
            }

            closeList();
            paragraph.push(trimmed);
        }

        flushParagraph();
        closeList();
        flushTable();
        return html.join('\n');
    }

    async function initArticlePage() {
        const container = document.getElementById('article-content');
        if (!container) return;

        const params = new URLSearchParams(window.location.search);
        const slug = params.get('slug');

        if (!slug) {
            container.innerHTML = '<div class="empty-state">No article specified. <a href="writing.html" style="text-decoration: underline;">Browse all writing</a>.</div>';
            return;
        }

        try {
            const items = await fetchJSONArray('data/publications.json');
            const item = items.find(i => i.slug === slug);

            if (!item || !item.markdownPath) {
                container.innerHTML = '<div class="empty-state">Article not found. <a href="writing.html" style="text-decoration: underline;">Browse all writing</a>.</div>';
                return;
            }

            const mdRes = await fetch(item.markdownPath);
            if (!mdRes.ok) throw new Error(`HTTP ${mdRes.status}`);
            const markdown = await mdRes.text();

            document.title = `${item.title} — Ravindra Valand`;
            const metaDesc = document.querySelector('meta[name="description"]');
            if (metaDesc && item.excerpt) metaDesc.setAttribute('content', item.excerpt);

            const tagsHTML = (item.tags || []).map(t => `<span class="tag">${escapeHTML(t)}</span>`).join('');

            container.innerHTML = `
                <header class="article-header">
                    <div class="article-meta-row" style="justify-content: flex-start; gap: 1rem;">
                        <span class="article-type-badge">${escapeHTML(item.type || 'Article')}</span>
                        <span>${escapeHTML(formatDate(item.date))}</span>
                        ${item.readingTime ? `<span>· ${escapeHTML(item.readingTime)}</span>` : ''}
                    </div>
                    <h1 class="article-title">${escapeHTML(item.title)}</h1>
                    <p class="article-subtitle">${escapeHTML(item.excerpt)}</p>
                    <div class="tag-list" style="margin-top: 1.15rem;">${tagsHTML}</div>
                </header>
                <div class="prose">
                    ${parseMarkdown(markdown)}
                </div>
            `;
        } catch (err) {
            console.error('Failed to render article:', err);
            container.innerHTML = '<div class="empty-state">Failed to load this article. Please try again later.</div>';
        }
    }

    /* ---------------- Contact Form (mailto) ---------------- */
    function initContactForm() {
        const form = document.getElementById('contact-form');
        if (!form) return;

        const nameInput = document.getElementById('name');
        const emailInput = document.getElementById('email');
        const messageInput = document.getElementById('message');

        function setError(input, errorId, hasError) {
            if (!input) return;
            input.classList.toggle('is-invalid', hasError);
            const errEl = document.getElementById(errorId);
            if (errEl) errEl.classList.toggle('show', hasError);
        }

        [
            [nameInput, 'name-error'],
            [emailInput, 'email-error'],
            [messageInput, 'message-error']
        ].forEach(([input, errId]) => {
            if (input) input.addEventListener('input', () => setError(input, errId, false));
        });

        form.addEventListener('submit', (e) => {
            e.preventDefault();
            const nameVal = nameInput.value.trim();
            const emailVal = emailInput.value.trim();
            const msgVal = messageInput.value.trim();
            const emailValid = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(emailVal);

            setError(nameInput, 'name-error', !nameVal);
            setError(emailInput, 'email-error', !emailValid);
            setError(messageInput, 'message-error', !msgVal);

            if (!nameVal || !emailValid || !msgVal) return;

            const subject = encodeURIComponent(`Inquiry from ${nameVal}`);
            const body = encodeURIComponent(`${msgVal}\n\n— ${nameVal} (${emailVal})`);
            window.location.href = `mailto:rvpc792@gmail.com?subject=${subject}&body=${body}`;
            showToast('Opening your email client…');
        });
    }

    /* ---------------- Footer ---------------- */
    function initFooter() {
        const yearEl = document.getElementById('footer-year');
        if (yearEl) yearEl.textContent = String(new Date().getFullYear());
    }

    /* ---------------- Boot ---------------- */
    function boot() {
        initTheme();
        initNavigation();
        initScrollReveal();
        initHomeWriting();
        initPaginatedCollection({
            listId: 'all-writing-list',
            paginationId: 'writing-pagination',
            searchId: 'writing-search',
            filterBarId: 'writing-filters',
            jsonUrl: 'data/publications.json',
            baseFolder: 'articles'
        });
        initPaginatedCollection({
            listId: 'editorial-grid',
            paginationId: 'editorial-pagination',
            searchId: 'editorial-search',
            filterBarId: null,
            jsonUrl: 'data/editorial.json',
            baseFolder: 'editorial'
        });
        initArticlePage();
        initReadingUX();
        initContactForm();
        initFooter();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
