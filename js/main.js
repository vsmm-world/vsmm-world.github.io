/* ==========================================================================
   RAVINDRA VALAND — PERSONAL BRAND & PUBLICATIONS PLATFORM
   Theme toggle, navigation, scroll reveals, publications loader,
   Markdown article renderer, live GitHub stats, and contact form.
   ========================================================================== */

(function () {
    'use strict';

    const GITHUB_USERNAME = 'vsmm-world';
    const GITHUB_API_BASE = 'https://api.github.com';
    const LANG_COLORS = {
        TypeScript: '#3178c6',
        JavaScript: '#f1e05a',
        Python: '#3572A5',
        HTML: '#e34c26',
        CSS: '#563d7c',
        Java: '#b07219',
        Kotlin: '#a97bff',
        PHP: '#8993be',
        EJS: '#a91e50',
        Shell: '#89e051',
        Dockerfile: '#384d54'
    };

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
    async function fetchPublications() {
        const res = await fetch('data/publications.json');
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        return Array.isArray(data) ? data : [];
    }

    function buildArticleCardHTML(item) {
        const isExternal = Boolean(item.externalUrl);
        const href = isExternal
            ? escapeHTML(item.externalUrl)
            : `article.html?slug=${encodeURIComponent(item.slug)}`;
        const targetAttrs = isExternal ? 'target="_blank" rel="noopener noreferrer"' : '';
        const actionLabel = isExternal ? 'Read Publication' : 'Read Article';
        const actionIcon = isExternal ? 'fa-arrow-up-right-from-square' : 'fa-arrow-right';
        const tagsHTML = (item.tags || []).slice(0, 3)
            .map(tag => `<span class="tag">${escapeHTML(tag)}</span>`)
            .join('');

        return `
            <article class="article-card">
                <div>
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
            const items = await fetchPublications();
            const featured = items.filter(i => i.featured !== false).slice(0, 6);
            let activeFilter = 'all';

            function render() {
                const filtered = activeFilter === 'all'
                    ? featured
                    : featured.filter(i => i.type === activeFilter);

                if (!filtered.length) {
                    grid.innerHTML = '<div class="empty-state">No entries found in this category yet.</div>';
                    return;
                }
                grid.innerHTML = filtered.map(buildArticleCardHTML).join('');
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

    async function initWritingPage() {
        const list = document.getElementById('all-writing-list');
        if (!list) return;

        try {
            const items = await fetchPublications();
            items.sort((a, b) => new Date(b.date) - new Date(a.date));

            let activeFilter = 'all';
            let query = '';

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
                        ...(item.tags || [])
                    ].join(' ').toLowerCase();
                    return haystack.includes(q);
                });

                if (!filtered.length) {
                    list.innerHTML = '<div class="empty-state">No articles or publications match your filter.</div>';
                    return;
                }
                list.innerHTML = filtered.map(buildArticleCardHTML).join('');
            }

            render();

            const filterBar = document.getElementById('writing-filters');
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

            const searchInput = document.getElementById('writing-search');
            if (searchInput) {
                searchInput.addEventListener('input', (e) => {
                    query = e.target.value;
                    render();
                });
            }
        } catch (err) {
            console.error('Failed to load writing index:', err);
            list.innerHTML = '<div class="empty-state">Unable to load publications index.</div>';
        }
    }

    /* ---------------- Lightweight Safe Markdown Parser ---------------- */
    function renderInlineMarkdown(text) {
        let out = escapeHTML(text);
        out = out.replace(/`([^`]+)`/g, '<code>$1</code>');
        out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
        out = out.replace(/\*([^*]+)\*/g, '<em>$1</em>');
        out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
        return out;
    }

    function parseMarkdown(md) {
        const lines = md.replace(/\r\n/g, '\n').split('\n');
        const html = [];
        let inCodeBlock = false;
        let codeLines = [];
        let listType = null; // 'ul' | 'ol'
        let paragraph = [];

        function flushParagraph() {
            if (paragraph.length) {
                html.push(`<p>${renderInlineMarkdown(paragraph.join(' '))}</p>`);
                paragraph = [];
            }
        }

        function closeList() {
            if (listType) {
                html.push(`</${listType}>`);
                listType = null;
            }
        }

        for (const line of lines) {
            if (line.trim().startsWith('```')) {
                flushParagraph();
                closeList();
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
            const items = await fetchPublications();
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

    /* ---------------- Live GitHub Data ---------------- */
    async function initGitHubData() {
        const reposEl = document.getElementById('gh-public-repos');
        if (!reposEl) return;

        const starsEl = document.getElementById('gh-total-stars');
        const followersEl = document.getElementById('gh-followers');
        const forksEl = document.getElementById('gh-total-forks');
        const langBar = document.getElementById('gh-lang-bar');
        const langLegend = document.getElementById('gh-lang-legend');
        const topReposEl = document.getElementById('gh-top-repos');

        try {
            const [profileRes, reposRes] = await Promise.all([
                fetch(`${GITHUB_API_BASE}/users/${GITHUB_USERNAME}`),
                fetch(`${GITHUB_API_BASE}/users/${GITHUB_USERNAME}/repos?per_page=100&sort=updated`)
            ]);

            if (!profileRes.ok || !reposRes.ok) {
                throw new Error('GitHub API request failed');
            }

            const [profile, repos] = await Promise.all([profileRes.json(), reposRes.json()]);

            const totalStars = repos.reduce((sum, r) => sum + (r.stargazers_count || 0), 0);
            const totalForks = repos.reduce((sum, r) => sum + (r.forks_count || 0), 0);

            reposEl.textContent = String(profile.public_repos ?? 0);
            if (starsEl) starsEl.textContent = String(totalStars);
            if (followersEl) followersEl.textContent = String(profile.followers ?? 0);
            if (forksEl) forksEl.textContent = String(totalForks);

            // Language breakdown (non-fork repos)
            const counts = {};
            repos.forEach(r => {
                if (!r.fork && r.language) {
                    counts[r.language] = (counts[r.language] || 0) + 1;
                }
            });
            const totalLangRepos = Object.values(counts).reduce((a, b) => a + b, 0) || 1;
            const sortedLangs = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 6);

            if (langBar && langLegend) {
                if (!sortedLangs.length) {
                    langLegend.innerHTML = '<div class="empty-state" style="padding: 1rem;">No language data available.</div>';
                } else {
                    langBar.innerHTML = sortedLangs.map(([lang, count], idx) => {
                        const pct = ((count / totalLangRepos) * 100).toFixed(1);
                        const color = LANG_COLORS[lang] || `hsl(${(idx * 55) % 360}, 65%, 55%)`;
                        return `<div class="lang-segment" style="width:${pct}%;background:${color};" title="${escapeHTML(lang)}: ${pct}%"></div>`;
                    }).join('');

                    langLegend.innerHTML = sortedLangs.map(([lang, count], idx) => {
                        const pct = ((count / totalLangRepos) * 100).toFixed(1);
                        const color = LANG_COLORS[lang] || `hsl(${(idx * 55) % 360}, 65%, 55%)`;
                        return `
                            <div class="lang-row">
                                <span class="lang-name-wrap">
                                    <span class="lang-dot" style="background:${color};"></span>
                                    <span>${escapeHTML(lang)}</span>
                                </span>
                                <span class="lang-pct">${pct}%</span>
                            </div>
                        `;
                    }).join('');
                }
            }

            // Top Repositories
            if (topReposEl) {
                const top = [...repos]
                    .sort((a, b) => (b.stargazers_count - a.stargazers_count) || (new Date(b.updated_at) - new Date(a.updated_at)))
                    .slice(0, 6);

                if (!top.length) {
                    topReposEl.innerHTML = '<div class="empty-state" style="padding: 1rem;">No public repositories found.</div>';
                } else {
                    topReposEl.innerHTML = top.map(repo => `
                        <a href="${escapeHTML(repo.html_url)}" target="_blank" rel="noopener noreferrer" class="repo-row">
                            <div>
                                <span class="repo-name">${escapeHTML(repo.name)}</span>
                                ${repo.language ? `<span class="repo-lang">${escapeHTML(repo.language)}</span>` : ''}
                            </div>
                            <div class="repo-stats">
                                <span><i class="far fa-star" aria-hidden="true"></i> ${repo.stargazers_count}</span>
                                <span><i class="fas fa-code-branch" aria-hidden="true"></i> ${repo.forks_count}</span>
                            </div>
                        </a>
                    `).join('');
                }
            }
        } catch (err) {
            console.error('GitHub telemetry error:', err);
            if (langLegend) {
                langLegend.innerHTML = '<div class="empty-state" style="padding: 1rem;">GitHub API rate limit reached or offline.</div>';
            }
            if (topReposEl) {
                topReposEl.innerHTML = '<div class="empty-state" style="padding: 1rem;">Unable to fetch repositories right now.</div>';
            }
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
        initWritingPage();
        initArticlePage();
        initGitHubData();
        initContactForm();
        initFooter();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
