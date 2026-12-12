const state = {
  mode: 'home', // 'home' | 'profile' | 'live' | 'explore' | 'cloud' | 'vault' | 'saved' | 'pricing'
  savedTab: 'creators', // 'creators' | 'favorites' | 'history'
  nextPage: 1,
  hasMore: false,
  loading: false,
  bulkLoading: false,
  cancelBulk: false,
  autoInfinite: true,
  compactGrid: false,
  minDuration: 0,
  multipartOnly: false,
  totalExpected: 0,
  items: [],
  homeLive: [],
  seenIds: new Set(),
  tracked: [],
  currentUser: null,
  membership: null,
  plans: [],
  contact: { telegram: '@esrabgaaa', url: 'https://t.me/esrabgaaa' },
  supportMessages: [],
  unreadMessages: 0,
  favoriteCreators: [],
  favorites: [],
  history: [],
  _sigs: {},
  ledgerMap: {},
  ledgerItems: [],
  vaultStatus: null,
  vaultFormHydrated: false,
  vaultPollTimer: null,
  directStatus: null,
  directFormHydrated: false,
  directPollTimer: null,
  activeInlineIdx: -1,
  activeModalIdx: -1,
  activeModalStream: null,
  activePartIdx: -1,
  modalEngine: 'hls',
  modalReqSeq: 0,
  inlineReqSeq: 0,
  profileProbeSeq: 0,
  pendingModalSeek: 0,
  savedVolume: Math.min(1, Math.max(0.05, Number(localStorage.getItem('sestompe_volume') ?? 1) || 1)),
  currentProfile: null,
  explorePreviewIds: [],
};

function canFreePreviewItem(it) {
  if (isActiveMember()) return false;
  if (state.mode !== 'explore') return false;
  if (!it || !it.documentId || it.isLive || it.source === 'direct') return false;
  if (it.freePreview) return true;
  return Array.isArray(state.explorePreviewIds) && state.explorePreviewIds.slice(0, 6).includes(it.documentId);
}

function clearPreviewLimiter(videoEl) {
  if (!videoEl) return;
  if (videoEl._previewCleanup) {
    try { videoEl._previewCleanup(); } catch (e) {}
    videoEl._previewCleanup = null;
  }
  videoEl._resetPreviewLimit = null;
}

function attachPreviewLimiter(videoEl, opts = {}) {
  clearPreviewLimiter(videoEl);
  if (!videoEl) return;
  const countdownEl = opts.countdownEl || null;
  const onReachLimit = opts.onReachLimit || null;
  const limitSec = Math.max(5, Number(opts.limitSec || 30));
  let endedShown = false;

  const updateCountdown = () => {
    const cur = Number(videoEl.currentTime || 0);
    const rem = Math.max(0, Math.ceil(limitSec - cur));
    if (countdownEl) {
      countdownEl.style.display = 'inline-flex';
      countdownEl.textContent = `⏱ Ücretsiz Ön İzleme · ${rem}sn`;
    }
    if (!endedShown && cur >= limitSec - 0.15) {
      endedShown = true;
      try { videoEl.pause(); } catch (e) {}
      try { videoEl.currentTime = limitSec; } catch (e) {}
      if (typeof onReachLimit === 'function') onReachLimit();
    }
  };

  const onSeeking = () => {
    if (Number(videoEl.currentTime || 0) > limitSec) {
      try { videoEl.currentTime = Math.max(0, limitSec - 0.5); } catch (e) {}
    }
  };

  const onEnded = () => {
    if (!endedShown) {
      endedShown = true;
      if (typeof onReachLimit === 'function') onReachLimit();
    }
  };

  videoEl.addEventListener('timeupdate', updateCountdown);
  videoEl.addEventListener('seeking', onSeeking);
  videoEl.addEventListener('ended', onEnded);
  updateCountdown();

  videoEl._resetPreviewLimit = () => {
    endedShown = false;
    try { videoEl.currentTime = 0; } catch (e) {}
    updateCountdown();
  };

  videoEl._previewCleanup = () => {
    videoEl.removeEventListener('timeupdate', updateCountdown);
    videoEl.removeEventListener('seeking', onSeeking);
    videoEl.removeEventListener('ended', onEnded);
    if (countdownEl) {
      countdownEl.style.display = 'none';
      countdownEl.textContent = '';
    }
  };
}

function createPreviewLoadingOverlay(text = '30sn ön izleme yükleniyor...') {
  const el = document.createElement('div');
  el.className = 'preview-loading-overlay';
  el.innerHTML = `<div class="preview-spinner"></div><span>${esc(text)}</span>`;
  return el;
}

function showModalPreviewEndOverlay(videoEl) {
  const ov = document.getElementById('modalPreviewOverlay');
  if (!ov) return;
  ov.innerHTML = `
    <span class="badge badge-free-preview">30 SANİYE TAMAMLANDI</span>
    <h3>Ücretsiz Ön İzleme Bitti</h3>
    <p>Yayının tamamını kesintisiz izlemek, HD indirmek ve 7/24 oto-kayıt başlatmak için VIP paket seçin (1 Gün 200 ₺ · 1 Ay 700 ₺ · 3 Ay 900 ₺ · 1 Yıl 2.000 ₺).</p>
    <div class="preview-end-actions">
      <button type="button" class="btn btn-sm" id="btnReplayModalPreview">Tekrar 30sn İzle</button>
      <button type="button" class="btn btn-primary btn-sm" onclick="closeModal(); switchNav('pricing');">VIP Paketler &amp; Siteden Yaz</button>
      <a href="https://t.me/esrabgaaa" target="_blank" rel="noopener" class="btn btn-sm btn-telegram">@esrabgaaa</a>
    </div>
  `;
  ov.style.display = 'flex';
  const rep = document.getElementById('btnReplayModalPreview');
  if (rep) {
    rep.onclick = () => {
      ov.style.display = 'none';
      if (videoEl && videoEl._resetPreviewLimit) videoEl._resetPreviewLimit();
      if (videoEl) playVideoSafe(videoEl);
    };
  }
}

const ACTIVE_MEDIA_ELS = new Set();

const SUN_ICON = '<svg class="icon icon-sm" viewBox="0 0 24 24"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>';
const MOON_ICON = '<svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function jsEsc(str) {
  return esc(
    String(str ?? '')
      .replace(/\\/g, '\\\\')
      .replace(/'/g, "\\'")
      .replace(/[\r\n\u2028\u2029]+/g, ' ')
  );
}

function fmtDuration(sec) {
  sec = Math.round(Number(sec) || 0);
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function fmtBytes(bytes) {
  bytes = Number(bytes) || 0;
  if (bytes <= 0) return '';
  const mb = bytes / (1024 * 1024);
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
  return `${mb.toFixed(1)} MB`;
}

function fmtDate(iso) {
  if (!iso) return '-';
  try {
    const d = new Date(iso);
    return d.toLocaleString('tr-TR', {
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch (e) {
    return iso;
  }
}

function fmtLiveAgo(iso) {
  if (!iso) return 'Canlı';
  try {
    const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
    if (diffSec < 60) return 'Az önce';
    const mins = Math.floor(diffSec / 60);
    if (mins < 60) return `${mins} dk canlı`;
    const hrs = Math.floor(mins / 60);
    const remM = mins % 60;
    return remM > 0 ? `${hrs} sa ${remM} dk` : `${hrs} sa canlı`;
  } catch (e) {
    return 'Canlı';
  }
}

function onThumbImgError(imgEl, fallbackAvatar) {
  if (!imgEl) return;
  const fb = (fallbackAvatar || '').trim();
  if (!imgEl.dataset.fbUsed && fb && (fb.startsWith('http://') || fb.startsWith('https://')) && imgEl.src !== fb) {
    imgEl.dataset.fbUsed = '1';
    imgEl.src = fb;
    return;
  }
  imgEl.onerror = null;
  imgEl.style.opacity = '0';
}

function platformClass(plat) {
  const p = (plat || '').toLowerCase();
  if (['tiktok', 'kick', 'twitch', 'bigo', 'youtube', 'tango'].includes(p)) {
    return `plat-${p}`;
  }
  return '';
}

function avatarMarkup(url, name, sizeCls = 'av-34') {
  const cleanName = String(name || 'U').replace(/^@/, '');
  const safeInit = (cleanName.replace(/[^a-zA-Z0-9\u00C0-\u024F]/g, '')[0] || 'U').toUpperCase();
  const safeUrl = String(url || '').trim();
  if (!safeUrl || (!safeUrl.startsWith('http://') && !safeUrl.startsWith('https://'))) {
    return `<div class="avatar-fallback ${sizeCls}">${safeInit}</div>`;
  }
  return `
    <img class="avatar-img ${sizeCls}" src="${esc(safeUrl)}" alt="${esc(cleanName)}" loading="lazy" decoding="async" referrerpolicy="no-referrer"
         onerror="this.outerHTML='<div class=&quot;avatar-fallback ${sizeCls}&quot;>${safeInit}</div>'">
  `;
}

// ----------------------------------------------------------------------
// Tri-Theme Engine (Siyah / Beyaz / Ten Rengi)
// ----------------------------------------------------------------------
function getTheme() {
  try {
    const saved = localStorage.getItem('sestompe_theme');
    if (saved === 'light' || saved === 'dark' || saved === 'sand') return saved;
  } catch (e) {}
  const cur = document.documentElement.getAttribute('data-theme');
  if (cur === 'light' || cur === 'dark' || cur === 'sand') return cur;
  return (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches) ? 'light' : 'dark';
}

function applyTheme(t) {
  const theme = ['dark', 'light', 'sand'].includes(t) ? t : 'dark';
  document.documentElement.setAttribute('data-theme', theme);
  try { localStorage.setItem('sestompe_theme', theme); } catch (e) {}
  const wrap = document.getElementById('btnThemeToggle');
  if (wrap) {
    wrap.querySelectorAll('[data-theme-choice]').forEach(btn => {
      const on = btn.dataset.themeChoice === theme;
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }
}

function toggleTheme() {
  const order = ['dark', 'light', 'sand'];
  const cur = getTheme();
  applyTheme(order[(order.indexOf(cur) + 1) % order.length]);
}

// ----------------------------------------------------------------------
// Multi-User Session, Favorites (Creators + Videos) & Watch History
// ----------------------------------------------------------------------
function apiFetch(url, opts = {}) {
  return fetch(url, opts).then(r => {
    if (r.status === 401 && !window.location.pathname.startsWith('/login')) {
      window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
    }
    return r;
  });
}

function isActiveMember() {
  const u = state.currentUser;
  if (!u) return false;
  if (u.role === 'admin') return true;
  if (u.isMember) return true;
  const m = u.membership || state.membership;
  return Boolean(m && m.active);
}

function showMembershipRequired(j, fallbackTitle = 'Aktif VIP Üyelik Gerekir') {
  openVipModal(fallbackTitle, (j && j.error) || 'Bu özelliği kullanmak için aktif üyelik gerekir.');
}

function summarizeRec(it) {
  return {
    id: it.id,
    documentId: it.documentId,
    createdAt: it.createdAt,
    totalDuration: it.totalDuration || 0,
    viewsCount: it.viewsCount || 0,
    downloadsCount: it.downloadsCount || 0,
    totalSizeBytes: it.totalSizeBytes || 0,
    previewUrl: it.previewUrl || '',
    posterUrl: it.posterUrl || '',
    partsCount: it.partsCount || 1,
    parts: it.parts || [],
    isLive: Boolean(it.isLive),
    source: it.source || '',
    directId: it.directId || '',
    directVideoUrl: it.directVideoUrl || '',
    fullDownloadUrl: it.fullDownloadUrl || '',
    width: it.width || 0,
    height: it.height || 0,
    follower: it.follower || { username: 'stream', type: 'tiktok', avatarUrl: '' },
  };
}

function syncFreePreviewBannerVisibility() {
  const previewBanner = document.getElementById('freePreviewBanner');
  if (!previewBanner) return;
  const u = state.currentUser;
  const isAdmin = Boolean(u && u.role === 'admin');
  const memberActive = isActiveMember();
  const hideOnStage = ['home', 'explore', 'pricing'].includes(state.mode);
  previewBanner.style.display = (u && !memberActive && !isAdmin && !hideOnStage) ? 'flex' : 'none';
}

function applyUserPermissionsUi() {
  const u = state.currentUser;
  const isAdmin = Boolean(u && u.role === 'admin');
  const memberActive = isActiveMember();
  const perms = (u && u.permissions) || {};
  const mem = (u && u.membership) || state.membership || {};

  const nameEl = document.getElementById('sidebarUserName');
  const roleEl = document.getElementById('sidebarUserRole');
  if (nameEl && u) nameEl.textContent = `@${u.username}`;
  if (roleEl && u) {
    roleEl.textContent = isAdmin ? 'ADMİN' : (memberActive ? 'VIP' : 'ÖN İZLEME');
    roleEl.className = isAdmin ? 'badge badge-emerald' : (memberActive ? 'badge badge-emerald' : 'badge');
  }

  const topName = document.getElementById('topAccountName');
  const topAvatar = document.getElementById('topAccountAvatar');
  const topDot = document.getElementById('topAccountDot');
  if (topName && u) topName.textContent = `@${u.username}`;
  if (topAvatar && u) {
    const ch = String(u.username || 'S').replace(/^@/, '')[0] || 'S';
    topAvatar.textContent = ch.toUpperCase();
  }
  if (topDot && u) {
    topDot.className = `top-account-dot ${(isAdmin || memberActive) ? 'is-vip' : 'is-preview'}`;
  }

  const planBadge = document.getElementById('sidebarPlanBadge');
  if (planBadge) {
    if (isAdmin) {
      planBadge.textContent = 'SINIRSIZ';
      planBadge.className = 'badge badge-emerald';
      planBadge.style.color = '';
      planBadge.style.borderColor = '';
    } else if (memberActive) {
      const rem = mem.remainingSeconds != null
        ? ` (${Math.max(1, Math.ceil(mem.remainingSeconds / 86400))}G)`
        : (mem.unlimited ? ' (SINIRSIZ)' : '');
      planBadge.textContent = `${mem.planName || 'AKTİF'}${rem}`;
      planBadge.className = 'badge badge-emerald';
      planBadge.style.color = '';
      planBadge.style.borderColor = '';
    } else {
      planBadge.textContent = 'ÖN İZLEME';
      planBadge.className = 'badge badge-amber-soft';
      planBadge.style.color = '';
      planBadge.style.borderColor = '';
    }
  }

  const navPricingBadge = document.getElementById('navPricingBadge');
  if (navPricingBadge) {
    navPricingBadge.textContent = isAdmin ? 'ADMİN' : (memberActive ? 'AKTİF' : 'ÜYE OL');
    navPricingBadge.className = `nav-count ${memberActive ? 'nav-count-emerald' : 'nav-count-amber'}`;
    navPricingBadge.style.background = '';
    navPricingBadge.style.color = '';
    navPricingBadge.style.borderColor = '';
  }

  const exploreFreeTag = document.getElementById('navExploreFreeTag');
  if (exploreFreeTag) {
    exploreFreeTag.style.display = (u && !isAdmin && !memberActive) ? 'inline-flex' : 'none';
  }

  const sidebarWatchlistWrap = document.getElementById('sidebarWatchlistWrap');
  if (sidebarWatchlistWrap) {
    sidebarWatchlistWrap.style.display = (isAdmin || memberActive) ? 'flex' : 'none';
  }

  const msgDot = document.getElementById('navMsgUnreadDot');
  const cnt = Number(state.unreadMessages || 0);
  if (msgDot) {
    msgDot.style.display = cnt > 0 ? 'inline-flex' : 'none';
    msgDot.textContent = String(cnt);
  }
  const mMsgDot = document.getElementById('mNavUnreadDot');
  if (mMsgDot) {
    mMsgDot.style.display = cnt > 0 ? 'inline-flex' : 'none';
    mMsgDot.textContent = String(cnt);
  }

  syncFreePreviewBannerVisibility();
  const exploreRibbon = document.getElementById('explorePreviewRibbon');
  if (exploreRibbon) {
    exploreRibbon.style.display = (u && !memberActive && !isAdmin && state.mode === 'explore') ? 'flex' : 'none';
  }

  const admBtn = document.getElementById('btnAdminLink');
  if (admBtn) admBtn.style.display = isAdmin ? 'inline-flex' : 'none';
  const vaultCfg = document.getElementById('vaultAdminConfigWrap');
  if (vaultCfg) vaultCfg.style.display = isAdmin ? 'block' : 'none';
  const navCloud = document.getElementById('navCloud');
  if (navCloud) navCloud.style.display = (isAdmin || memberActive) ? 'flex' : 'none';
  const drawerCloudBtn = document.getElementById('drawerCloudBtn');
  if (drawerCloudBtn) {
    const allowed = Boolean(isAdmin || memberActive);
    drawerCloudBtn.dataset.allowed = allowed ? '1' : '0';
    drawerCloudBtn.classList.toggle('is-allowed', allowed);
  }
  const navVault = document.getElementById('navVault');
  if (navVault) navVault.style.display = (isAdmin || (memberActive && perms.canViewVault)) ? 'flex' : 'none';
  const btnCleanErr = document.getElementById('btnVaultCleanupErrors');
  if (btnCleanErr) btnCleanErr.style.display = isAdmin ? 'inline-flex' : 'none';

  renderPricingView();
}

async function loadCurrentUser() {
  try {
    const r = await apiFetch('/api/me');
    if (!r.ok) return null;
    const j = await r.json();
    if (!j.ok || !j.user) return null;
    state.currentUser = j.user;
    state.membership = j.user.membership || null;
    if (Array.isArray(j.plans) && j.plans.length) state.plans = j.plans;
    if (j.contact) state.contact = j.contact;
    state.unreadMessages = Number(j.unreadMessages || 0);
    state.favoriteCreators = Array.isArray(j.favoriteCreators) ? j.favoriteCreators : [];
    state.favorites = Array.isArray(j.favoriteVideos) ? j.favoriteVideos : [];
    state.history = Array.isArray(j.watchHistory) ? j.watchHistory : [];
    applyUserPermissionsUi();
    updateSavedCountBadge();
    renderHomeFavCreatorsStrip();
    renderSidebarWatchlist();
    if (state.currentProfile) updateHeroFavCreatorButton();
    return j.user;
  } catch (e) {
    return null;
  }
}

function openVipModal(title = 'Aktif VIP Üyelik Gerekir', desc = '') {
  const bd = document.getElementById('vipModalBackdrop');
  if (!bd) return;
  const tEl = document.getElementById('vipModalTitle');
  const dEl = document.getElementById('vipModalDesc');
  if (tEl && title) tEl.textContent = title;
  if (dEl && desc) dEl.textContent = desc;
  bd.classList.add('open');
}

function closeVipModal() {
  const bd = document.getElementById('vipModalBackdrop');
  if (bd) bd.classList.remove('open');
}

function copyContactHandle() {
  const handle = (state.contact && state.contact.telegram) || '@esrabgaaa';
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(handle).then(() => {
      showToast(`${handle} kopyalandı!`);
    }).catch(() => showToast(`Telegram: ${handle}`));
  } else {
    showToast(`Telegram: ${handle}`);
  }
}

function selectPlanForMessage(planId) {
  closeVipModal();
  switchNav('pricing');
  const sel = document.getElementById('supportPlanSel');
  if (sel) sel.value = planId || '';
  const inp = document.getElementById('supportMsgInput');
  const planObj = (state.plans || []).find(p => p.id === planId);
  if (inp) {
    if (!inp.value.trim() && planObj) {
      inp.value = `${planObj.name} (${planObj.priceLabel}) paketi almak istiyorum. Bilgi verebilir misiniz?`;
    }
    setTimeout(() => inp.focus(), 80);
  }
}

function renderPricingView() {
  const titleEl = document.getElementById('pricingStatusTitle');
  const descEl = document.getElementById('pricingStatusDesc');
  const cardEl = document.getElementById('pricingStatusCard');
  const gridEl = document.getElementById('pricingGrid');
  const u = state.currentUser;
  const mem = (u && u.membership) || state.membership || {};
  const isAdmin = Boolean(u && u.role === 'admin');
  const active = isActiveMember();

  if (titleEl && descEl && cardEl) {
    cardEl.classList.toggle('preview-mode', !active && !isAdmin);
    if (isAdmin) {
      titleEl.textContent = 'Yönetici Hesabı · Sınırsız Yetki';
      descEl.textContent = 'Admin paneli (/admin) üzerinden kullanıcı üyeliklerini ve gelen mesajları yönetebilirsiniz.';
    } else if (active) {
      const exp = mem.expiresAt ? fmtDate(mem.expiresAt) : 'Süresiz';
      const rem = mem.remainingText ? ` · Kalan: ${mem.remainingText}` : '';
      titleEl.textContent = `Aktif Üyelik: ${mem.planName || 'VIP'} ✅`;
      descEl.textContent = `Tüm yayınlar, Anlar araması ve gizli oto-kayıt sisteminiz açık. Bitiş: ${exp}${rem}`;
    } else {
      titleEl.textContent = 'Ön İzleme Modu · Üyelik Bekleniyor';
      descEl.textContent = 'Yayınları izlemek, indirmek ve kişisel 7/24 oto-kayıt sistemini açmak için paket seçip @esrabgaaa veya aşağıdaki mesaj kutusundan yazın.';
    }
  }

  if (gridEl) {
    const plans = (state.plans && state.plans.length) ? state.plans : [
      { id: '1d', name: '1 Günlük Geçiş', priceLabel: '200 ₺', periodLabel: '24 Saat', badge: '', features: ['Canlı & arşiv izleme', 'Kişiye özel oto-kayıt', 'Anlar & MP4 indirme'] },
      { id: '1m', name: '1 Aylık Üyelik', priceLabel: '700 ₺', periodLabel: '30 Gün', badge: '', features: ['30 gün tam erişim', 'Kişiye özel gizli oto-kayıt', 'Anlar & sınırsız MP4'] },
      { id: '3m', name: '3 Aylık VIP', priceLabel: '900 ₺', periodLabel: '90 Gün', badge: 'Popüler', features: ['3 ay kesintisiz yayın', 'Gizli 7/24 oto-kayıt', 'Hızlı klip & MP4 indirme'] },
      { id: '1y', name: '1 Yıllık Pro', priceLabel: '2.000 ₺', periodLabel: '365 Gün', badge: 'En Avantajlı', features: ['1 yıl limitsiz tam erişim', '7/24 kişisel sunucu kaydı', 'Öncelikli @esrabgaaa desteği'] },
    ];
    gridEl.innerHTML = plans.map(p => {
      const isFeat = p.id === '3m';
      return `
        <div class="pricing-card ${isFeat ? 'featured' : ''}">
          ${p.badge ? `<span class="pricing-badge">${esc(p.badge)}</span>` : ''}
          <div class="pricing-title">${esc(p.name)}</div>
          <div class="pricing-price-row">
            <span class="pricing-price">${esc(p.priceLabel)}</span>
            <span class="pricing-period">/ ${esc(p.periodLabel)}</span>
          </div>
          <ul class="pricing-features">
            ${(p.features || []).map(f => `<li><span>${esc(f)}</span></li>`).join('')}
          </ul>
          <button type="button" class="btn ${isFeat ? 'btn-primary' : ''} btn-sm" style="width:100%" onclick="selectPlanForMessage('${jsEsc(p.id)}')">Bu Paketi Talep Et</button>
        </div>
      `;
    }).join('');
  }
}

async function loadSupportMessages() {
  const listEl = document.getElementById('supportMessagesList');
  if (!listEl) return;
  try {
    const r = await apiFetch('/api/messages');
    if (!r.ok) return;
    const j = await r.json();
    if (!j.ok) return;
    state.supportMessages = Array.isArray(j.messages) ? j.messages : [];
    state.unreadMessages = 0;
    const msgDot = document.getElementById('navMsgUnreadDot');
    if (msgDot) msgDot.style.display = 'none';
    renderSupportMessages();
  } catch (e) {
    // ignore transient poll error
  }
}

function renderSupportMessages() {
  const listEl = document.getElementById('supportMessagesList');
  if (!listEl) return;
  const msgs = state.supportMessages || [];
  if (!msgs.length) {
    listEl.innerHTML = '<div style="font-size:12.5px;color:var(--muted);text-align:center;padding:18px">Henüz mesaj yok. Aşağıdan paket seçip yöneticiye doğrudan yazabilirsiniz.</div>';
    return;
  }
  const planName = pid => {
    const found = (state.plans || []).find(p => p.id === pid);
    return found ? `${found.name} (${found.priceLabel})` : pid;
  };
  listEl.innerHTML = msgs.map(m => {
    const cls = m.sender === 'admin' ? 'admin' : 'user';
    const who = m.sender === 'admin' ? 'Yönetici (@esrabgaaa)' : 'Siz';
    const pBadge = m.planId ? `<span class="badge" style="font-size:10px;padding:1px 6px">${esc(planName(m.planId))}</span>` : '';
    return `
      <div class="chat-bubble ${cls}">
        <div class="chat-meta"><strong>${esc(who)}</strong><span>${esc(fmtDate(m.createdAt))}</span></div>
        ${pBadge ? `<div style="margin:2px 0">${pBadge}</div>` : ''}
        <div>${esc(m.text)}</div>
      </div>
    `;
  }).join('');
  listEl.scrollTop = listEl.scrollHeight;
}

async function sendSupportMessage() {
  const inp = document.getElementById('supportMsgInput');
  const sel = document.getElementById('supportPlanSel');
  const btn = document.getElementById('btnSendSupportMsg');
  const text = (inp ? inp.value : '').trim();
  const planId = sel ? sel.value : '';
  if (!text) {
    showToast('Lütfen göndermek istediğiniz mesajı yazın.', true);
    return;
  }
  if (btn) btn.disabled = true;
  try {
    const r = await apiFetch('/api/messages', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, planId }),
    });
    const j = await r.json();
    if (!j.ok) {
      showToast(j.error || 'Mesaj gönderilemedi', true);
      return;
    }
    if (inp) inp.value = '';
    showToast('Mesajınız yöneticiye iletildi!');
    await loadSupportMessages();
  } catch (e) {
    showToast(e.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function loadSavedStorage() {
  updateSavedCountBadge();
}

function persistSavedStorage() {
  updateSavedCountBadge();
}

function updateSavedCountBadge() {
  const el = document.getElementById('navSavedCount');
  if (el) el.textContent = (state.favoriteCreators?.length || 0) + (state.favorites?.length || 0);
}

function isFavoriteCreator(platform, username) {
  const pl = (platform || 'tiktok').toLowerCase();
  const ul = (username || '').replace(/^@/, '').toLowerCase();
  return (state.favoriteCreators || []).some(
    x => (x.platform || '').toLowerCase() === pl && (x.username || '').toLowerCase() === ul
  );
}

async function toggleFavoriteCreator(platform, username, nickname = '', avatarUrl = '', evt = null) {
  if (evt) {
    evt.stopPropagation();
    evt.preventDefault();
  }
  const cleanUser = (username || '').replace(/^@/, '').trim();
  const cleanPlat = (platform || 'tiktok').trim().toLowerCase();
  if (!cleanUser) return;
  try {
    const r = await apiFetch('/api/favorites/creators/toggle', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        platform: cleanPlat,
        username: cleanUser,
        nickname: nickname || cleanUser,
        avatarUrl: avatarUrl || '',
      }),
    });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || 'Favori yayıncı güncellenemedi');
    state.favoriteCreators = j.items || [];
    updateSavedCountBadge();
    renderHomeFavCreatorsStrip();
    renderSidebarWatchlist();
    if (state.mode === 'cloud') renderCloudTrackedGrid();
    if (state.mode === 'profile') updateHeroFavCreatorButton();
    if (state.mode === 'saved' && state.savedTab === 'creators') renderSavedView();
    showToast(j.favorited ? `@${cleanUser} favori yayıncılara eklendi ★` : `@${cleanUser} favori yayıncılardan çıkarıldı.`);
  } catch (e) {
    showToast(e.message, true);
  }
}

function toggleCurrentProfileFavCreator() {
  const p = state.currentProfile;
  if (!p || !p.username) return;
  toggleFavoriteCreator(p.type || 'tiktok', p.username, p.nickname || p.username, p.avatarUrl || '');
}

function openSavedFavoriteCreators() {
  switchNav('saved');
  switchSavedTab('creators');
}

function isFavorite(docId) {
  return (state.favorites || []).some(x => x && x.documentId === docId);
}

async function toggleFavorite(idx, evt) {
  if (evt) {
    evt.stopPropagation();
    evt.preventDefault();
  }
  const it = state.items[idx];
  if (!it || !it.documentId) return;
  const btn = document.getElementById(`fav-btn-${idx}`);
  try {
    const r = await apiFetch('/api/favorites/videos/toggle', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ recording: summarizeRec(it) }),
    });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || 'Favori güncellenemedi');
    state.favorites = j.items || [];
    if (btn) btn.classList.toggle('active', Boolean(j.favorited));
    updateSavedCountBadge();
    showToast(j.favorited ? 'Favorilere kaydedildi.' : 'Favorilerden çıkarıldı.');
    if (state.mode === 'saved' && state.savedTab === 'favorites') {
      renderSavedView();
    }
  } catch (e) {
    showToast(e.message, true);
  }
}

function recordWatchHistory(it) {
  if (!it || !it.documentId) return;
  const sum = summarizeRec(it);
  state.history = (state.history || []).filter(x => x && x.documentId !== it.documentId);
  state.history.unshift(sum);
  if (state.history.length > 60) state.history.length = 60;
  apiFetch('/api/history/record', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ recording: sum }),
  }).catch(() => {});
}

function switchSavedTab(tab) {
  state.savedTab = (tab === 'history' || tab === 'creators') ? tab : 'favorites';
  document.getElementById('btnSavedFavCreators')?.classList.toggle('active', state.savedTab === 'creators');
  document.getElementById('btnSavedFavs')?.classList.toggle('active', state.savedTab === 'favorites');
  document.getElementById('btnSavedHist')?.classList.toggle('active', state.savedTab === 'history');
  renderSavedView();
}

async function clearSavedTab() {
  stopActiveInlineCard();
  try {
    await apiFetch('/api/history/clear', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: state.savedTab }),
    });
  } catch (e) {}
  if (state.savedTab === 'history') {
    state.history = [];
    showToast('İzleme geçmişi temizlendi.');
  } else if (state.savedTab === 'creators') {
    state.favoriteCreators = [];
    renderHomeFavCreatorsStrip();
    renderSidebarWatchlist();
    showToast('Favori yayıncılar temizlendi.');
  } else {
    state.favorites = [];
    showToast('Favori videolar temizlendi.');
  }
  updateSavedCountBadge();
  renderSavedView();
}

function renderSavedView() {
  stopActiveInlineCard();
  stopAllMedia();
  state.modalReqSeq++;
  const grid = document.getElementById('savedGrid');
  if (!grid) return;

  if (state.savedTab === 'creators') {
    const favC = state.favoriteCreators || [];
    if (!favC.length) {
      grid.innerHTML = `
        <div class="empty-state">
          <div style="font-size:15px;font-weight:700;color:var(--text);margin-bottom:6px">Henüz favori yayıncı yok</div>
          <div>Yayıncı profilinde veya Oto-Kayıt kartlarında "★ Favori" butonuna basarak en sevdiğiniz yayıncıları buraya sabitleyebilirsiniz.</div>
        </div>`;
      return;
    }
    const liveMap = (state.directStatus && state.directStatus.trackedLiveMap) || {};
    const actList = (state.directStatus && state.directStatus.activeRecordings) || [];
    grid.innerHTML = favC.map(c => {
      const plat = (c.platform || 'tiktok').toLowerCase();
      const uname = c.username || '';
      const key = `${plat}:${uname.toLowerCase()}`;
      const lm = liveMap[key];
      const act = actList.find(a => (a.platform || '').toLowerCase() === plat && (a.username || '').toLowerCase() === uname.toLowerCase());
      const isLive = Boolean(act || (lm && lm.isLive));
      const tracked = isCreatorTracked(plat, uname);
      return `
        <div class="fav-creator-card">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:10px">
            <div style="display:flex;align-items:center;gap:10px;min-width:0">
              ${avatarMarkup((lm && lm.avatarUrl) || c.avatarUrl, uname, 'av-44')}
              <div style="min-width:0">
                <div style="font-weight:700;font-size:14.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">@${esc(uname)}</div>
                <div style="font-size:12px;color:var(--muted)">${esc((lm && lm.nickname) || c.nickname || uname)} · <span class="badge ${platformClass(plat)}">${esc(plat.toUpperCase())}</span></div>
              </div>
            </div>
            ${isLive ? '<span class="badge badge-live">CANLI</span>' : '<span class="badge">Çevrimdışı</span>'}
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <button type="button" class="btn btn-primary btn-xs" onclick="quickProfile('${jsEsc(plat)}', '${jsEsc(uname)}')">Arşivi Aç</button>
            ${act ? `<button type="button" class="btn btn-emerald btn-xs" onclick="openDirectActiveModal('${jsEsc(act.recordingId)}')">Canlı İzle</button>` : ''}
            ${!tracked ? `<button type="button" class="btn btn-emerald-soft btn-xs" onclick="checkAndTrackCreator('${jsEsc(uname)}', '${jsEsc(plat)}')">Oto-Kayda Al</button>` : '<span class="badge badge-emerald">Takip Ediliyor</span>'}
            <button type="button" class="btn btn-xs fav-star-btn is-fav" onclick="toggleFavoriteCreator('${jsEsc(plat)}', '${jsEsc(uname)}')">★ Çıkar</button>
          </div>
        </div>
      `;
    }).join('');
    return;
  }

  const list = state.savedTab === 'history' ? (state.history || []) : (state.favorites || []);
  state.items = list.map(x => ({ ...x }));
  grid.innerHTML = '';
  if (!state.items.length) {
    const emptyMsg = state.savedTab === 'history'
      ? 'Henüz izlenen bir yayın yok. Bir videoyu oynattığınızda otomatik buraya eklenir.'
      : 'Henüz favori eklenmedi. Kartların sağ üstündeki yer imi simgesine basarak kaydedebilirsiniz.';
    grid.innerHTML = `
      <div class="empty-state">
        <div style="font-size:15px;font-weight:700;color:var(--text);margin-bottom:6px">Liste boş</div>
        <div>${emptyMsg}</div>
      </div>`;
    return;
  }
  renderCardsInto(state.items, 0, 'savedGrid');
}

// ----------------------------------------------------------------------
// UI Feedback & Navigation
// ----------------------------------------------------------------------
function showError(msg) {
  const el = document.getElementById('errorBanner');
  if (!msg) {
    el.style.display = 'none';
    el.textContent = '';
    return;
  }
  el.textContent = msg;
  el.style.display = 'block';
}

function showToast(msg, isError = false) {
  const el = document.getElementById('toastBanner');
  if (!el) return;
  if (!msg) {
    el.classList.remove('show', 'is-error');
    return;
  }
  el.classList.toggle('is-error', Boolean(isError));
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._timer);
  el._timer = setTimeout(() => {
    el.classList.remove('show');
  }, 4400);
}

function toggleMobileSidebar(open) {
  const next = Boolean(open);
  document.getElementById('sidebar').classList.toggle('open', next);
  document.getElementById('sidebarBackdrop').classList.toggle('open', next);
  document.body.style.overflow = next ? 'hidden' : '';
}

function syncPlatformPills(plat) {
  const clean = (plat || '').toLowerCase();
  document.querySelectorAll('#platformBar .plat-pill').forEach(btn => {
    btn.classList.toggle('active', (btn.dataset.plat || '') === clean);
  });
}

function selectPlatformPill(plat) {
  const clean = (plat || '').toLowerCase();
  document.getElementById('selPlatform').value = clean;
  syncPlatformPills(clean);
  if (state.mode === 'home') {
    loadHomeFeed(false);
  } else if (state.mode === 'profile') {
    setMode('home');
    loadHomeFeed(false);
  } else {
    triggerSearch();
  }
}

function triggerViewEnter(el) {
  if (!el) return;
  el.classList.remove('view-enter');
  void el.offsetWidth;
  el.classList.add('view-enter');
}

function setMode(m) {
  state.mode = m;
  const navMap = {
    home: ['navHome', 'mNavHome'],
    profile: ['navExplore', 'mNavExplore'],
    live: ['navLive', 'mNavLive'],
    explore: ['navExplore', 'mNavExplore'],
    moments: ['navMoments', 'mNavMoments'],
    cloud: ['navCloud', 'drawerCloudBtn'],
    vault: ['navVault'],
    saved: ['navSaved'],
    pricing: ['navPricing', 'mNavPricing'],
  };
  document.querySelectorAll('.nav-item, .mob-nav-btn').forEach(el => el.classList.remove('active'));
  (navMap[m] || []).forEach(id => document.getElementById(id)?.classList.add('active'));

  const isFeed = ['home', 'profile', 'live', 'explore'].includes(m);
  const feedEl = document.getElementById('feedWorkspace');
  const momEl = document.getElementById('momentsView');
  const savEl = document.getElementById('savedView');
  const cldEl = document.getElementById('cloudView');
  const vltEl = document.getElementById('vaultView');
  const pv = document.getElementById('pricingView');

  feedEl.style.display = isFeed ? 'block' : 'none';
  momEl.style.display = m === 'moments' ? 'flex' : 'none';
  savEl.style.display = m === 'saved' ? 'flex' : 'none';
  cldEl.style.display = m === 'cloud' ? 'flex' : 'none';
  vltEl.style.display = m === 'vault' ? 'flex' : 'none';
  if (pv) pv.style.display = m === 'pricing' ? 'flex' : 'none';

  if (isFeed) triggerViewEnter(feedEl);
  else if (m === 'moments') triggerViewEnter(momEl);
  else if (m === 'saved') triggerViewEnter(savEl);
  else if (m === 'cloud') triggerViewEnter(cldEl);
  else if (m === 'vault') triggerViewEnter(vltEl);
  else if (m === 'pricing') triggerViewEnter(pv);

  syncFreePreviewBannerVisibility();

  const homeSec = document.getElementById('homeSections');
  if (homeSec) homeSec.style.display = m === 'home' ? 'flex' : 'none';

  const feedControlsBar = document.getElementById('feedControlsBar');
  if (feedControlsBar) feedControlsBar.style.display = isFeed ? 'flex' : 'none';

  const platBar = document.getElementById('platformBar');
  if (platBar) platBar.style.display = (m === 'home' || m === 'live' || m === 'explore') ? 'flex' : 'none';

  const exploreRibbon = document.getElementById('explorePreviewRibbon');
  if (exploreRibbon) {
    exploreRibbon.style.display = (state.currentUser && !isActiveMember() && m === 'explore') ? 'flex' : 'none';
  }

  if (m !== 'profile') {
    document.getElementById('profileBanner').style.display = 'none';
  }
  if (m !== 'explore') {
    document.getElementById('exploreCreatorHint').style.display = 'none';
  }

  const inp = document.getElementById('inpQuery');
  if (m === 'profile') {
    inp.placeholder = 'Yayıncı kullanıcı adı veya profil linki yapıştır...';
    if (!document.getElementById('selPlatform').value) {
      document.getElementById('selPlatform').value = 'tiktok';
    }
  } else if (m === 'live') {
    inp.placeholder = 'Canlı yayınlarda yayıncı ara veya platform seç...';
  } else if (m === 'moments') {
    inp.placeholder = 'Yayıncı ara (@kullanici), profil linki yapıştır veya sahne ara...';
  } else {
    inp.placeholder = 'Yayıncı (@kullanici) veya link...';
  }
}

function switchNav(navMode) {
  const prevMode = state.mode;
  toggleMobileSidebar(false);
  stopActiveInlineCard();
  stopAllMedia();
  state.modalReqSeq++;
  state.inlineReqSeq++;
  state.profileProbeSeq++;
  state.cancelBulk = true;

  if ((navMode === 'cloud' || navMode === 'vault') && state.currentUser && !isActiveMember()) {
    openVipModal(
      'Oto-Kayıt & Arşiv İçin VIP Üyelik Gerekir',
      'Kişiye özel 7/24 oto-kayıt ve bulut arşivi kullanmak için aktif üyelik paketi seçin veya @esrabgaaa ile iletişime geçin.'
    );
    navMode = 'pricing';
  }

  if (prevMode === 'profile' && ['home', 'live', 'explore', 'moments'].includes(navMode)) {
    document.getElementById('selPlatform').value = '';
  }

  if (navMode !== 'saved') {
    const sg = document.getElementById('savedGrid');
    if (sg) sg.innerHTML = '';
  }
  if (['saved', 'moments', 'cloud', 'vault', 'pricing'].includes(navMode)) {
    const g = document.getElementById('grid');
    if (g) g.innerHTML = '';
  }

  if (navMode === 'pricing') {
    setMode('pricing');
    renderPricingView();
    loadSupportMessages();
    return;
  }

  if (navMode === 'moments') {
    setMode('moments');
    loadMomentsCount(false);
    const ms = getMomentsState();
    const mq = document.getElementById('momentsQuery');
    if (ms.items && ms.items.length) {
      state.items = [...ms.items];
    } else if (mq && mq.value.trim()) {
      searchMoments(false);
    } else {
      loadMomentsFeed(false);
    }
    return;
  }

  if (navMode === 'saved') {
    document.getElementById('grid').innerHTML = '';
    setMode('saved');
    renderSavedView();
    return;
  }
  if (navMode === 'vault') {
    setMode('vault');
    loadVaultStatus(true);
    loadVaultLedger();
    ensureVaultPolling();
    return;
  }
  if (navMode === 'cloud') {
    setMode('cloud');
    loadTrackedCreators();
    loadDirectStatus(true);
    ensureDirectPolling();
    return;
  }
  if (navMode === 'home') {
    document.getElementById('inpQuery').value = '';
    setMode('home');
    syncPlatformPills(document.getElementById('selPlatform').value);
    loadHomeFeed(false);
    return;
  }
  if (navMode === 'live') {
    document.getElementById('inpQuery').value = '';
    setMode('live');
    syncPlatformPills(document.getElementById('selPlatform').value);
    triggerSearch();
    return;
  }
  document.getElementById('inpQuery').value = '';
  setMode('explore');
  syncPlatformPills(document.getElementById('selPlatform').value);
  triggerSearch();
}

function onPlatformSelectChange() {
  const val = document.getElementById('selPlatform').value;
  syncPlatformPills(val);
  if (state.mode === 'cloud') {
    document.getElementById('cloudPlatform').value = val || 'tiktok';
    return;
  }
  if (state.mode === 'home') {
    loadHomeFeed(false);
    return;
  }
  triggerSearch();
}

function parseSmartInput(raw) {
  raw = (raw || '').trim();
  const lsrProf = raw.match(/\/my\/([a-z0-9_-]+)\/@?([^/?#]+)/i);
  if (lsrProf) return { mode: 'profile', platform: lsrProf[1].toLowerCase(), query: lsrProf[2].replace(/^@/, '') };

  const patterns = [
    [/(?:https?:\/\/)?(?:www\.)?tiktok\.com\/@([^\/\s?#]+)/i, 'tiktok'],
    [/(?:https?:\/\/)?(?:www\.)?twitch\.tv\/([^\/\s?#]+)/i, 'twitch'],
    [/(?:https?:\/\/)?(?:www\.)?kick\.com\/([^\/\s?#]+)/i, 'kick'],
    [/(?:https?:\/\/)?(?:www\.)?youtube\.com\/(?:@|c\/|channel\/)([^\/\s?#]+)/i, 'youtube'],
    [/(?:https?:\/\/)?(?:www\.)?bigo\.tv\/(?:[a-z]{2}\/)?(?:user\/)?([^\/\s?#]+)/i, 'bigo'],
    [/(?:https?:\/\/)?(?:www\.|play\.|bj\.)?(?:afreecatv\.com|sooplive\.co\.kr)\/(?:station\/)?([^\/\s?#]+)/i, 'afreecatv'],
    [/(?:https?:\/\/)?(?:www\.)?pandalive\.co\.kr\/(?:live\/)?play\/([^\/\s?#]+)/i, 'pandalive'],
    [/(?:https?:\/\/)?(?:www\.)?liveme\.com\/(?:[a-z]{2}\/)?u\/([^\/\s?#]+)/i, 'liveme'],
    [/(?:https?:\/\/)?(?:www\.)?mixch\.tv\/u\/([^\/\s?#]+)/i, 'mixch'],
    [/(?:https?:\/\/)?(?:www\.)?twitcasting\.tv\/(?:c:)?([^\/\s?#]+)/i, 'twitcast'],
    [/(?:https?:\/\/)?(?:www\.)?chzzk\.naver\.com\/(?:live\/)?([a-f0-9]{32})/i, 'chzzk'],
    [/(?:https?:\/\/)?(?:www\.)?younow\.com\/([a-zA-Z0-9._-]+)/i, 'younow'],
  ];
  for (const [rx, plat] of patterns) {
    const m = raw.match(rx);
    if (m) return { mode: 'profile', platform: plat, query: m[1].replace(/^@/, '') };
  }

  const mExp = raw.match(/[?&]search=([^&#]+)/i);
  if (mExp) {
    return { mode: 'explore', platform: document.getElementById('selPlatform').value, query: decodeURIComponent(mExp[1]) };
  }
  if (raw.startsWith('@')) {
    return { mode: 'profile', platform: document.getElementById('selPlatform').value || 'tiktok', query: raw.slice(1) };
  }
  if (raw && !raw.includes(' ') && (state.mode === 'home' || state.mode === 'saved' || state.mode === 'cloud' || state.mode === 'vault' || state.mode === 'pricing')) {
    return { mode: 'profile', platform: document.getElementById('selPlatform').value || 'tiktok', query: raw };
  }
  return { mode: state.mode, platform: document.getElementById('selPlatform').value, query: raw };
}

function quickProfile(platform, username) {
  toggleMobileSidebar(false);
  stopActiveInlineCard();
  stopAllMedia();
  state.modalReqSeq++;
  document.getElementById('selPlatform').value = platform || 'tiktok';
  document.getElementById('inpQuery').value = username;
  if (document.getElementById('selSort').value.startsWith('client:')) {
    document.getElementById('selSort').value = 'createdAt:desc';
  }
  setMode('profile');
  triggerSearch();
}

function toggleGridDensity() {
  state.compactGrid = !state.compactGrid;
  document.getElementById('grid').classList.toggle('compact', state.compactGrid);
  document.getElementById('savedGrid')?.classList.toggle('compact', state.compactGrid);
  document.getElementById('skeletonGrid').classList.toggle('compact', state.compactGrid);
  document.getElementById('lblGridDensity').textContent = state.compactGrid ? 'Standart' : 'Kompakt';
}

function toggleFilterDrawer(force) {
  const drawer = document.getElementById('filterDrawer');
  const btn = document.getElementById('btnToggleFilters');
  if (!drawer) return;
  const next = (typeof force === 'boolean') ? force : !drawer.classList.contains('is-open');
  drawer.classList.toggle('is-open', next);
  if (btn) btn.classList.toggle('active', next);
}

function toggleMomentsFilterDrawer(force) {
  const drawer = document.getElementById('momentsFilterDrawer');
  const btn = document.getElementById('btnToggleMomentsFilters');
  if (!drawer) return;
  const next = (typeof force === 'boolean') ? force : !drawer.classList.contains('is-open');
  drawer.classList.toggle('is-open', next);
  if (btn) btn.classList.toggle('active', next);
}

function updateFilterActiveIndicator() {
  const dot = document.getElementById('filterActiveDot');
  if (!dot) return;
  const active = Boolean(state.minDuration > 0 || state.multipartOnly);
  dot.style.display = active ? 'inline-block' : 'none';
}

function setMinDuration(sec, btnEl) {
  state.minDuration = Number(sec) || 0;
  document.querySelectorAll('[data-min-dur]').forEach(b => b.classList.remove('active'));
  if (btnEl) btnEl.classList.add('active');
  updateFilterActiveIndicator();
  applyClientFilters();
}

function toggleMultipartOnly() {
  state.multipartOnly = !state.multipartOnly;
  document.getElementById('chipMultipart').classList.toggle('active', state.multipartOnly);
  updateFilterActiveIndicator();
  applyClientFilters();
}

function applyClientFilters() {
  if (state.mode === 'saved') return;
  let visible = 0;
  state.items.forEach((it, idx) => {
    const card = document.getElementById(`card-${idx}`);
    if (!card) return;
    const okDur = (it.totalDuration || 0) >= state.minDuration;
    const okMulti = !state.multipartOnly || (it.partsCount > 1);
    const show = okDur && okMulti;
    card.style.display = show ? '' : 'none';
    if (show) visible++;
  });
  updateSummaryText(visible);
}

function onSortChange() {
  const val = document.getElementById('selSort').value;
  if (val.startsWith('client:')) {
    stopActiveInlineCard();
    if (val === 'client:duration_desc') {
      state.items.sort((a, b) => (b.totalDuration || 0) - (a.totalDuration || 0));
    } else if (val === 'client:size_desc') {
      state.items.sort((a, b) => (b.totalSizeBytes || 0) - (a.totalSizeBytes || 0));
    }
    const targetId = state.mode === 'saved' ? 'savedGrid' : 'grid';
    document.getElementById(targetId).innerHTML = '';
    renderCardsInto(state.items, 0, targetId);
    applyClientFilters();
    if (state.hasMore) {
      showToast('İpucu: En uzun yayınları tüm arşivden sıralamak için "Tümünü Yükle" kullanabilirsiniz.');
    }
    return;
  }
  if (state.mode === 'home') {
    loadHomeFeed(false);
    return;
  }
  triggerSearch();
}

function updateSummaryText(visibleCount) {
  const loaded = state.items.length;
  const vis = (typeof visibleCount === 'number') ? visibleCount : loaded;
  const filterNote = vis !== loaded ? ` · Filtre: ${vis}` : '';
  if (state.mode === 'profile' && state.totalExpected > 0) {
    const doneMark = state.hasMore ? '' : ' (Tamamı)';
    document.getElementById('resultSummary').textContent = `${loaded} / ${state.totalExpected} yayın${filterNote}${doneMark}`;
  } else {
    document.getElementById('resultSummary').textContent = `${loaded} yayın${filterNote}${state.hasMore ? ' · Devamı var' : ''}`;
  }
  const lc = document.getElementById('profLoadedCount');
  if (lc) lc.textContent = loaded;

  const showMore = state.hasMore && state.mode !== 'saved' && state.mode !== 'cloud' && state.mode !== 'vault';
  document.getElementById('btnLoadMore').style.display = showMore ? 'inline-flex' : 'none';
  document.getElementById('btnBottomLoadAll').style.display = showMore ? 'inline-flex' : 'none';
  document.getElementById('btnTopLoadAll').style.display = showMore ? 'inline-flex' : 'none';

  const bBanner = document.getElementById('btnBannerLoadAll');
  if (bBanner) {
    if (showMore && state.mode === 'profile') {
      bBanner.style.display = 'inline-flex';
      bBanner.querySelector('span').textContent = state.totalExpected > loaded
        ? `Tümünü Yükle (${state.totalExpected})`
        : 'Tüm Arşivi Yükle';
    } else {
      bBanner.style.display = 'none';
    }
  }
}

// Automatically redirect on 401 from any protected /api/* endpoint
if (typeof window !== 'undefined' && typeof window.fetch === 'function') {
  const _origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    return _origFetch(input, init).then(resp => {
      try {
        const u = typeof input === 'string' ? input : (input && input.url) || '';
        if (resp.status === 401 && u.includes('/api/') && !window.location.pathname.startsWith('/login')) {
          window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
        }
      } catch (e) {}
      return resp;
    });
  };
}

// ----------------------------------------------------------------------
// Real Home Feed (/api/home)
// ----------------------------------------------------------------------
function renderHomeFavCreatorsStrip() {
  const sec = document.getElementById('homeFavCreatorsSection');
  const strip = document.getElementById('homeFavCreatorsStrip');
  if (!sec || !strip) return;
  const favC = state.favoriteCreators || [];
  if (!favC.length) {
    sec.style.display = 'none';
    strip.innerHTML = '';
    return;
  }
  sec.style.display = 'block';
  const liveMap = (state.directStatus && state.directStatus.trackedLiveMap) || {};
  const actList = (state.directStatus && state.directStatus.activeRecordings) || [];
  strip.innerHTML = favC.slice(0, 18).map(c => {
    const plat = (c.platform || 'tiktok').toLowerCase();
    const uname = c.username || '';
    const key = `${plat}:${uname.toLowerCase()}`;
    const lm = liveMap[key];
    const act = actList.find(a => (a.platform || '').toLowerCase() === plat && (a.username || '').toLowerCase() === uname.toLowerCase());
    const dotCls = act ? 'live' : ((lm && lm.isLive) ? 'live' : '');
    const clickJs = act
      ? `openDirectActiveModal('${jsEsc(act.recordingId)}')`
      : `quickProfile('${jsEsc(plat)}', '${jsEsc(uname)}')`;
    return `
      <div class="fav-creator-chip" onclick="${clickJs}" title="${act ? 'Canlı Yayını İzle' : 'Profili Aç'}">
        ${avatarMarkup((lm && lm.avatarUrl) || c.avatarUrl, uname, 'av-28')}
        <span>★ @${esc(uname)}</span>
        ${dotCls ? '<span class="watch-status-dot live"></span>' : ''}
      </div>
    `;
  }).join('');
}

function renderHomeTrackedStrip() {
  const sec = document.getElementById('homeTrackedSection');
  const strip = document.getElementById('homeTrackedStrip');
  if (!sec || !strip) return;
  if (!state.tracked.length) {
    sec.style.display = 'none';
    strip.innerHTML = '';
    return;
  }
  sec.style.display = 'block';
  strip.innerHTML = state.tracked.slice(0, 16).map(it => {
    const dotCls = it.autoRecord === false ? 'watchlist' : (it.isLive ? 'live' : (it.cloudStatus === 'recording' ? '' : 'watchlist'));
    return `
      <div class="tracked-chip" onclick="quickProfile('${jsEsc(it.platform)}', '${jsEsc(it.username)}')">
        ${avatarMarkup(it.avatarUrl, it.username, 'av-28')}
        <span>@${esc(it.username)}</span>
        <span class="watch-status-dot ${dotCls}"></span>
      </div>
    `;
  }).join('');
}

function renderHomeHeroSpotlight() {
  const deck = document.getElementById('homeHeroSpotlight');
  if (!deck) return;

  const picked = [];
  const seenDocs = new Set();
  const pushFromList = (list, origin) => {
    (list || []).forEach((it, idx) => {
      if (picked.length >= 3 || !it || !it.documentId || seenDocs.has(it.documentId)) return;
      const thumb = (it.previewUrl || (it.follower && it.follower.avatarUrl) || '').trim();
      if (!thumb) return;
      seenDocs.add(it.documentId);
      picked.push({ item: it, origin, idx });
    });
  };

  pushFromList(state.homeLive, 'live');
  pushFromList(state.items, 'feed');

  if (!picked.length) {
    deck.innerHTML = `
      <div class="hero-deck-card slot-2" onclick="switchNav('moments')">
        <div class="hero-deck-skel"></div>
        <div class="hero-deck-scrim"></div>
        <div class="hero-deck-meta">
          <span class="hero-deck-user">Anlar (AI Sahne Arama)</span>
          <span class="badge badge-mono">AI</span>
        </div>
      </div>
      <div class="hero-deck-card slot-1" onclick="switchNav('live')">
        <div class="hero-deck-skel"></div>
        <div class="hero-deck-scrim"></div>
        <div class="hero-deck-meta">
          <span class="hero-deck-user">Canlı Yayınlar</span>
          <span class="badge badge-live">CANLI</span>
        </div>
      </div>
      <div class="hero-deck-card slot-0" onclick="switchNav('explore')">
        <div class="hero-deck-skel"></div>
        <div class="hero-deck-scrim"></div>
        <div class="hero-deck-play">
          <svg class="icon icon-lg" style="margin-left:2px" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>
        </div>
        <div class="hero-deck-meta">
          <span class="hero-deck-user">Keşfet · 6×30sn Ücretsiz</span>
          <span class="badge badge-emerald">ÜCRETSİZ</span>
        </div>
      </div>
    `;
    return;
  }

  // Render back cards first (slot-2, slot-1), front card last (slot-0)
  const slots = picked.length === 1
    ? [{ entry: picked[0], slot: 0 }]
    : picked.length === 2
      ? [{ entry: picked[1], slot: 1 }, { entry: picked[0], slot: 0 }]
      : [{ entry: picked[2], slot: 2 }, { entry: picked[1], slot: 1 }, { entry: picked[0], slot: 0 }];

  deck.innerHTML = slots.map(({ entry, slot }) => {
    const it = entry.item;
    const f = it.follower || {};
    const uname = f.username || 'stream';
    const plat = (f.type || 'tiktok').toUpperCase();
    const pCls = platformClass(f.type);
    const thumb = it.previewUrl || f.avatarUrl || '';
    const isLive = Boolean(it.isLive || entry.origin === 'live');
    const clickJs = entry.origin === 'live' ? `openLiveItem(${entry.idx})` : `openModal(${entry.idx})`;
    const durBadge = isLive ? '<span class="badge badge-live">CANLI</span>' : `<span class="badge badge-mono">${esc(fmtDuration(it.totalDuration))}</span>`;
    return `
      <div class="hero-deck-card slot-${slot}" onclick="${clickJs}" title="@${esc(uname)} (${esc(plat)})">
        <img src="${esc(thumb)}" alt="@${esc(uname)}" loading="lazy" decoding="async" referrerpolicy="no-referrer"
             onerror="onThumbImgError(this, '${jsEsc(f.avatarUrl || '')}')">
        <div class="hero-deck-scrim"></div>
        ${slot === 0 ? `<div class="hero-deck-play"><svg class="icon icon-lg" style="margin-left:2px" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg></div>` : ''}
        <div class="hero-deck-meta">
          <span class="hero-deck-user">@${esc(uname)}</span>
          <div style="display:flex;align-items:center;gap:5px;flex-shrink:0">
            <span class="badge ${pCls}">${esc(plat)}</span>
            ${durBadge}
          </div>
        </div>
      </div>
    `;
  }).join('');
}

function renderHomeLiveCarousel() {
  const sec = document.getElementById('homeLiveSection');
  const wrap = document.getElementById('homeLiveCarousel');
  const pill = document.getElementById('homeLiveSummaryPill');
  if (!sec || !wrap) return;

  const items = state.homeLive || [];
  if (pill) {
    if (items.length > 0) {
      pill.style.display = 'inline-flex';
      pill.textContent = `${items.length} CANLI`;
    } else {
      pill.style.display = 'none';
    }
  }

  if (!items.length) {
    sec.style.display = 'none';
    wrap.innerHTML = '';
    renderHomeHeroSpotlight();
    return;
  }

  sec.style.display = 'block';
  wrap.innerHTML = items.slice(0, 14).map((it, li) => {
    const f = it.follower || {};
    const pCls = platformClass(f.type);
    const timeLabel = (it.isLive && !it.totalDuration) ? fmtLiveAgo(it.createdAt) : fmtDuration(it.totalDuration);
    return `
      <article class="live-card">
        <div class="live-card-thumb" onclick="openLiveItem(${li})">
          <img src="${esc(it.previewUrl)}" alt="${esc(f.username)}" loading="lazy" decoding="async" referrerpolicy="no-referrer"
               onerror="onThumbImgError(this, '${jsEsc(f.avatarUrl || '')}')">
          <div class="thumb-scrim"></div>
          <div class="badge-tl">
            <span class="badge badge-live">CANLI</span>
            <span class="badge ${pCls}">${esc((f.type || 'tiktok').toUpperCase())}</span>
          </div>
          <div class="badge-br">
            <span class="badge badge-mono">${esc(timeLabel)}</span>
          </div>
        </div>
        <div class="live-card-body">
          <div class="creator-trigger" style="min-width:0" onclick="quickProfile('${jsEsc(f.type || 'tiktok')}', '${jsEsc(f.username || '')}')">
            ${avatarMarkup(f.avatarUrl || it.previewUrl, f.username, 'av-28')}
            <div class="creator-handle" style="font-size:13px">@${esc(f.username || 'unknown')}</div>
          </div>
          <div style="display:flex;align-items:center;gap:5px;flex-shrink:0">
            ${it.liveUrl ? `<a href="${esc(it.liveUrl)}" target="_blank" rel="noopener" class="btn btn-danger-soft btn-xs" title="Platformda Canlı İzle">Canlı</a>` : ''}
            <button type="button" class="btn btn-primary btn-xs" onclick="openLiveItem(${li})">Aç</button>
          </div>
        </div>
      </article>
    `;
  }).join('');
  renderHomeHeroSpotlight();
}

function openLiveItem(liveIdx) {
  const liveIt = state.homeLive[liveIdx];
  if (!liveIt) return;
  let idx = state.items.findIndex(x => x && x.documentId === liveIt.documentId);
  if (idx < 0) {
    idx = state.items.length;
    state.items.push(liveIt);
    if (liveIt.documentId) state.seenIds.add(liveIt.documentId);
  }
  openModal(idx);
}

async function loadHomeFeed(forceFresh = false) {
  state.cancelBulk = true;
  stopActiveInlineCard();
  stopAllMedia();
  state.modalReqSeq++;
  state.loading = true;
  state.nextPage = 1;
  state.totalExpected = 0;
  state.items = [];
  state.seenIds = new Set();
  state.currentProfile = null;
  showError('');

  document.getElementById('grid').innerHTML = '';
  document.getElementById('skeletonGrid').style.display = 'grid';
  document.getElementById('btnLoadMore').style.display = 'none';

  const platform = document.getElementById('selPlatform').value;
  let sort = document.getElementById('selSort').value;
  if (sort.startsWith('client:')) sort = 'createdAt:desc';

  try {
    const r = await fetch(`/api/home?type=${encodeURIComponent(platform)}&sort=${encodeURIComponent(sort)}${forceFresh ? '&fresh=1' : ''}`);
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || 'Ana sayfa yüklenemedi');

    state.homeLive = j.live || [];
    if (Array.isArray(j.tracked)) {
      state.tracked = j.tracked;
      renderSidebarWatchlist();
    }
    renderHomeTrackedStrip();
    renderHomeLiveCarousel();

    state.nextPage = j.nextPage || 3;
    state.hasMore = Boolean(j.hasMore);

    const incoming = [];
    for (const it of (j.items || [])) {
      if (!it || !it.documentId || state.seenIds.has(it.documentId)) continue;
      state.seenIds.add(it.documentId);
      incoming.push(it);
    }
    state.items = incoming;
    renderHomeHeroSpotlight();
    renderCardsInto(incoming, 0, 'grid');
    applyClientFilters();
  } catch (e) {
    showError(e.message);
    state.hasMore = false;
  } finally {
    state.loading = false;
    document.getElementById('skeletonGrid').style.display = 'none';
    updateSummaryText();
  }
}

async function triggerSearch() {
  state.cancelBulk = true;
  stopActiveInlineCard();
  stopAllMedia();
  state.modalReqSeq++;
  const rawVal = document.getElementById('inpQuery').value.trim();
  const smart = parseSmartInput(rawVal);

  if (!smart.query && ['profile', 'saved', 'cloud', 'vault', 'moments', 'pricing'].includes(state.mode)) {
    switchNav('home');
    return;
  }
  if (!smart.query && state.mode === 'home') {
    loadHomeFeed(false);
    return;
  }

  if (['cloud', 'vault', 'saved', 'moments', 'pricing'].includes(state.mode)) {
    setMode(smart.query ? smart.mode : 'home');
  } else if (smart.mode !== state.mode && smart.query) {
    setMode(smart.mode);
  }

  if (smart.platform && document.getElementById('selPlatform').value !== smart.platform) {
    document.getElementById('selPlatform').value = smart.platform;
  }
  syncPlatformPills(document.getElementById('selPlatform').value);
  document.getElementById('inpQuery').value = smart.query;

  state.nextPage = 1;
  state.totalExpected = 0;
  state.items = [];
  state.seenIds = new Set();
  state.currentProfile = null;
  document.getElementById('grid').innerHTML = '';
  document.getElementById('exploreCreatorHint').style.display = 'none';
  await fetchPage(1, false, 2);
}

async function loadNextPage() {
  if (state.loading || state.bulkLoading || !state.hasMore || state.mode === 'saved') return;
  await fetchPage(state.nextPage, true, 2);
}

async function loadAllRemainingVideos() {
  if (state.bulkLoading || !state.hasMore) return;
  state.bulkLoading = true;
  state.cancelBulk = false;
  const wrap = document.getElementById('bulkProgressWrap');
  const txt = document.getElementById('bulkProgressText');
  const fill = document.getElementById('bulkProgressFill');
  wrap.style.display = 'flex';

  let waves = 0;
  try {
    while (state.hasMore && !state.cancelBulk && waves < 60) {
      waves++;
      const est = state.totalExpected || Math.max(state.items.length + 60, 100);
      const pct = Math.min(95, Math.round((state.items.length / est) * 100));
      fill.style.width = `${pct}%`;
      txt.textContent = state.totalExpected
        ? `Arşiv yükleniyor: ${state.items.length} / ${state.totalExpected} video...`
        : `Yayınlar yükleniyor: ${state.items.length} video...`;
      await fetchPage(state.nextPage, true, 5);
    }
    fill.style.width = '100%';
    if (!state.cancelBulk) {
      showToast(`Toplam ${state.items.length} videonun tamamı yüklendi.`);
    }
  } finally {
    state.bulkLoading = false;
    wrap.style.display = 'none';
  }
}

async function fetchPage(page, append, batchPages = 2) {
  const q = document.getElementById('inpQuery').value.trim().replace(/^@/, '');
  const platform = document.getElementById('selPlatform').value;
  let sort = document.getElementById('selSort').value;
  if (sort.startsWith('client:')) sort = 'createdAt:desc';

  if (state.mode === 'profile' && !q) {
    switchNav('home');
    return;
  }

  state.loading = true;
  showError('');
  if (!append) {
    document.getElementById('skeletonGrid').style.display = 'grid';
  }
  document.getElementById('btnLoadMore').style.display = 'none';

  try {
    let url;
    if (state.mode === 'profile') {
      const plat = platform || 'tiktok';
      url = `/api/profile?type=${encodeURIComponent(plat)}&username=${encodeURIComponent(q)}&sort=${encodeURIComponent(sort)}&page=${page}&batch=${batchPages}`;
    } else if (state.mode === 'live') {
      url = `/api/live?type=${encodeURIComponent(platform)}&page=${page}&batch=${batchPages}`;
    } else {
      // Both 'explore' and infinite pagination of 'home' fetch /api/explore
      url = `/api/explore?search=${encodeURIComponent(q)}&type=${encodeURIComponent(platform)}&sort=${encodeURIComponent(sort)}&page=${page}&batch=${batchPages}`;
    }

    let r = await fetch(url);
    let j = await r.json();
    if (!j.ok) throw new Error(j.error || 'Veri alınamadı');

    // Graceful fallback: if a plain keyword search in profile mode returns empty page 1, switch to explore search
    if (state.mode === 'profile' && page === 1 && (!j.items || j.items.length === 0) && !j.profile && q) {
      setMode('explore');
      const expRes = await fetch(`/api/explore?search=${encodeURIComponent(q)}&type=&sort=${encodeURIComponent(sort)}&page=1&batch=2`);
      const expJson = await expRes.json();
      if (expJson.ok) j = expJson;
    }

    state.nextPage = j.nextPage || (page + batchPages);
    state.hasMore = Boolean(j.hasMore);
    if (Array.isArray(j.freePreviewIds)) {
      state.explorePreviewIds = j.freePreviewIds;
    }

    if (state.mode === 'profile') {
      if (j.platform && document.getElementById('selPlatform').value !== j.platform) {
        document.getElementById('selPlatform').value = j.platform;
      }
      if (j.totalCount) state.totalExpected = j.totalCount;
      if (j.profile) renderProfileBanner(j.profile);
      document.getElementById('exploreCreatorHint').style.display = 'none';
    } else {
      document.getElementById('profileBanner').style.display = 'none';
    }

    let incoming = (j.items || []).filter(it => {
      if (!it || !it.documentId || state.seenIds.has(it.documentId)) return false;
      state.seenIds.add(it.documentId);
      return true;
    });

    if (state.mode === 'live' && q) {
      const ql = q.toLowerCase();
      incoming = incoming.filter(it => ((it.follower || {}).username || '').toLowerCase().includes(ql));
    }

    if (incoming.length === 0 && page > 1) {
      state.hasMore = false;
    }

    const startIdx = state.items.length;
    state.items = append ? state.items.concat(incoming) : incoming;

    renderCardsInto(incoming, startIdx, 'grid');
    applyClientFilters();

    if (state.mode === 'explore' && q && state.items.length > 0) {
      const firstF = state.items[0].follower || {};
      if (firstF.username && firstF.username.toLowerCase().includes(q.toLowerCase())) {
        const hint = document.getElementById('exploreCreatorHint');
        hint.style.display = 'flex';
        document.getElementById('hintCreatorText').textContent = `@${firstF.username} (${(firstF.type || 'tiktok').toUpperCase()})`;
        document.getElementById('btnHintGoProfile').onclick = () => quickProfile(firstF.type || 'tiktok', firstF.username);
      }
    }
  } catch (e) {
    showError(e.message);
    state.hasMore = false;
  } finally {
    state.loading = false;
    document.getElementById('skeletonGrid').style.display = 'none';
    updateSummaryText();
  }
}

function getTrackedEntry(platform, username) {
  const pl = (platform || '').toLowerCase();
  const us = (username || '').toLowerCase();
  return state.tracked.find(t => (t.platform || '').toLowerCase() === pl && (t.username || '').toLowerCase() === us) || null;
}

function isCreatorTracked(platform, username) {
  return Boolean(getTrackedEntry(platform, username));
}

function updateHeroFavCreatorButton() {
  const btn = document.getElementById('btnHeroFavCreator');
  if (!btn || !state.currentProfile) return;
  const fav = isFavoriteCreator(state.currentProfile.type, state.currentProfile.username);
  btn.classList.toggle('is-fav', fav);
  const sp = btn.querySelector('span');
  if (sp) sp.textContent = fav ? 'Favoride ★' : 'Favori';
}

function updateHeroToggleRecordButton() {
  const btn = document.getElementById('btnHeroToggleRecord');
  if (!btn || !state.currentProfile) return;
  const ent = getTrackedEntry(state.currentProfile.type, state.currentProfile.username);
  if (!ent) {
    btn.style.display = 'none';
    return;
  }
  const on = ent.autoRecord !== false;
  btn.style.display = 'inline-flex';
  btn.className = `rec-toggle-pill ${on ? 'is-on' : 'is-off'}`;
  const sp = btn.querySelector('span');
  if (sp) sp.textContent = on ? 'Oto-Kayıt: Açık' : 'Oto-Kayıt: Duraklatıldı';
}

function updateHeroTrackButton() {
  const btn = document.getElementById('btnHeroCloudTrack');
  if (!btn || !state.currentProfile) return;
  const tracked = isCreatorTracked(state.currentProfile.type, state.currentProfile.username);
  btn.className = tracked ? 'btn btn-emerald-soft btn-sm' : 'btn btn-primary btn-sm';
  btn.querySelector('span').textContent = tracked ? 'Takipte' : 'Bulut Oto-Kayda Al';
  updateHeroFavCreatorButton();
  updateHeroToggleRecordButton();
}

async function toggleCreatorAutoRecord(platform, username, nextAuto, btnEl) {
  if (btnEl) btnEl.disabled = true;
  try {
    const r = await fetch('/api/cloud/toggle-record', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        type: platform || 'tiktok',
        username,
        autoRecord: Boolean(nextAuto),
        stopActive: !nextAuto,
      }),
    });
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || 'Ayar değiştirilemedi');
    await loadTrackedCreators();
    await loadDirectStatus(false);
    showToast(
      nextAuto
        ? `@${username} için otomatik canlı kayıt AÇILDI.`
        : `@${username} için otomatik canlı kayıt DURDURULDU (yayıncı takipte kalır).`
    );
  } catch (e) {
    showToast(e.message, true);
  } finally {
    if (btnEl) btnEl.disabled = false;
  }
}

function toggleCurrentProfileAutoRecord(btnEl) {
  const p = state.currentProfile;
  if (!p || !p.username) return;
  const ent = getTrackedEntry(p.type || 'tiktok', p.username);
  if (!ent) return;
  toggleCreatorAutoRecord(p.type || 'tiktok', p.username, ent.autoRecord === false, btnEl);
}

function renderProfileBanner(p) {
  state.currentProfile = p;
  state.currentProfileLive = null;
  const banner = document.getElementById('profileBanner');
  banner.style.display = 'flex';

  const av = p.avatarUrl || '';
  document.getElementById('profAvatarSlot').innerHTML = avatarMarkup(av, p.username, 'av-84');
  document.getElementById('profAvatarWrap').classList.toggle('is-live', Boolean(p.isRecording));

  document.getElementById('profName').textContent = '@' + (p.username || '');
  const platBadge = document.getElementById('profPlatform');
  platBadge.textContent = (p.type || 'tiktok').toUpperCase();
  platBadge.className = `badge ${platformClass(p.type)}`;

  const liveBadge = document.getElementById('profLiveBadge');
  liveBadge.textContent = 'CANLI KAYITTA';
  liveBadge.style.display = p.isRecording ? 'inline-flex' : 'none';

  const watchBtn = document.getElementById('btnHeroWatchLive');
  if (watchBtn) watchBtn.style.display = 'none';
  const recBtn = document.getElementById('btnHeroDirectRecord');
  if (recBtn) {
    recBtn.className = 'btn btn-emerald btn-sm';
    const sp = recBtn.querySelector('span');
    if (sp) sp.textContent = 'Şimdi Kesin Kaydet';
  }

  const cEl = document.getElementById('profCountry');
  if (p.countryCode && p.countryCode !== '-') {
    cEl.style.display = 'inline-flex';
    cEl.textContent = p.countryCode;
  } else {
    cEl.style.display = 'none';
  }
  if (p.recordingsCount) state.totalExpected = p.recordingsCount;
  document.getElementById('profRecs').textContent = p.recordingsCount ?? state.items.length;
  document.getElementById('profViews').textContent = p.viewsCount ?? 0;
  document.getElementById('profLast').textContent = fmtDate(p.lastRecordingAt);
  document.getElementById('profOrigLink').href = `https://my.livestreamrecorder.com/my/${p.type || 'tiktok'}/@${p.username}`;
  updateHeroTrackButton();
  probeProfileLiveBanner(p.type || 'tiktok', p.username);
}

async function probeProfileLiveBanner(platform, username) {
  if (!username) return;
  const seq = ++state.profileProbeSeq;
  const lc = await checkDirectLivePlay(platform || 'tiktok', username, false);
  if (
    seq !== state.profileProbeSeq ||
    state.mode !== 'profile' ||
    !state.currentProfile ||
    (state.currentProfile.username || '').toLowerCase() !== username.toLowerCase()
  ) {
    return;
  }
  state.currentProfileLive = lc;
  if (!lc || !lc.ok || !lc.isLive) return;

  const liveBadge = document.getElementById('profLiveBadge');
  if (liveBadge) {
    liveBadge.style.display = 'inline-flex';
    liveBadge.textContent = lc.alreadyRecording
      ? 'CANLI KAYDEDİLİYOR'
      : `ŞU AN CANLI · ${lc.viewerCount || 0} izleyici`;
  }
  document.getElementById('profAvatarWrap')?.classList.add('is-live');

  const watchBtn = document.getElementById('btnHeroWatchLive');
  if (watchBtn && lc.canDirectPlay) {
    watchBtn.style.display = 'inline-flex';
  }

  const recBtn = document.getElementById('btnHeroDirectRecord');
  if (recBtn && lc.alreadyRecording) {
    recBtn.className = 'btn btn-emerald-soft btn-sm';
    const sp = recBtn.querySelector('span');
    if (sp) sp.textContent = 'Kaydediliyor...';
  }
}

async function quickWatchLiveFromProfile() {
  if (!isActiveMember()) {
    openVipModal('Canlı Yayın İzlemek İçin VIP Üyelik Gerekir', 'Ön izleme modundasınız. Canlı yayınları izlemek için paketlerden birini seçin veya @esrabgaaa ile iletişime geçin.');
    return;
  }
  const p = state.currentProfile;
  if (!p || !p.username) return;
  const btn = document.getElementById('btnHeroWatchLive');
  if (btn) btn.disabled = true;
  try {
    let lc = state.currentProfileLive;
    if (!lc || !lc.canDirectPlay) {
      lc = await checkDirectLivePlay(p.type || 'tiktok', p.username, true);
      state.currentProfileLive = lc;
    }
    if (lc && lc.isLive && lc.canDirectPlay) {
      openLiveDirectStreamModal(p.type || 'tiktok', p.username, lc);
    } else if (lc && lc.isLive) {
      showToast('Canlı akış doğrudan açılamadı — "Şimdi Kesin Kaydet" ile kaydetmeyi deneyebilirsiniz.', true);
    } else {
      showToast(`@${p.username} şu an canlı yayında değil.`, true);
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function isDocBackedUp(docId) {
  const dests = state.ledgerMap[docId];
  if (!dests) return false;
  return Object.values(dests).some(d => d && d.ok);
}

function buildThumbMarkup(it, idx) {
  const f = it.follower || {};
  const pCls = platformClass(f.type);
  const backedUp = isDocBackedUp(it.documentId);
  const isFree = canFreePreviewItem(it);
  const isLocked = Boolean(state.currentUser && !isActiveMember() && !isFree);
  const favCls = isFavorite(it.documentId) ? 'active' : '';
  const altHover = (it.posterUrl && it.posterUrl !== it.previewUrl) ? it.posterUrl : '';
  const durLabel = (it.isLive && !it.totalDuration) ? fmtLiveAgo(it.createdAt) : fmtDuration(it.totalDuration);

  let statusBadge = '';
  if (it.isLive) {
    statusBadge = '<span class="badge badge-live">CANLI</span>';
  } else if (isFree) {
    statusBadge = '<span class="badge badge-free-preview">30 sn Ücretsiz</span>';
  } else if (isLocked) {
    statusBadge = '<span class="badge badge-vip-lock">VIP</span>';
  } else if (it.source === 'direct') {
    statusBadge = '<span class="badge badge-emerald">Kesin Kayıt</span>';
  } else if (backedUp) {
    statusBadge = '<span class="badge badge-emerald badge-yedekli">Yedekli</span>';
  } else if (it.partsCount > 1) {
    statusBadge = `<span class="badge badge-mono">${it.partsCount} Part</span>`;
  }

  const playIcon = isLocked
    ? '<svg class="icon icon-md" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>'
    : '<svg class="icon icon-lg" style="margin-left:2px" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>';

  return `
    <img class="thumb-img" src="${esc(it.previewUrl)}" alt="${esc(f.username || '')}" loading="lazy" decoding="async" referrerpolicy="no-referrer"
         onerror="onThumbImgError(this, '${jsEsc(f.avatarUrl || '')}')"
         onmouseenter="if(this.dataset.alt) this.src=this.dataset.alt"
         onmouseleave="if(this.dataset.orig) this.src=this.dataset.orig"
         data-orig="${esc(it.previewUrl)}" data-alt="${esc(altHover)}">
    <div class="thumb-scrim"></div>
    <div class="thumb-overlay" onclick="playInline(${idx})">
      <div class="play-circle">${playIcon}</div>
    </div>
    ${isActiveMember() ? `
    <button type="button" class="thumb-fav-btn ${favCls}" id="fav-btn-${idx}" onclick="toggleFavorite(${idx}, event)" title="Favorilere Ekle / Çıkar" aria-label="Favori">
      <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z"/></svg>
    </button>` : ''}
    <div class="badge-tl" id="badge-tl-${idx}">
      <span class="badge ${pCls}">${esc((f.type || 'tiktok').toUpperCase())}</span>
      ${statusBadge}
      ${(!it.isLive && !isFree && !isLocked && it.source === 'direct' && backedUp) ? '<span class="badge badge-emerald badge-yedekli">Yedekli</span>' : ''}
    </div>
    <div class="badge-br">
      <span class="badge badge-mono" id="dur-badge-${idx}">${esc(isFree ? ('30sn · ' + durLabel) : durLabel)}</span>
    </div>
  `;
}

function renderCardsInto(items, offset, containerId = 'grid') {
  const grid = document.getElementById(containerId);
  if (!grid) return;
  if (!items.length && offset === 0) {
    grid.innerHTML = `
      <div class="empty-state">
        <div style="font-size:15px;font-weight:700;color:var(--text);margin-bottom:6px">Kayıt bulunamadı</div>
        <div>Arama terimini, platform seçimini veya filtreleri değiştirmeyi deneyin.</div>
      </div>`;
    return;
  }

  const frag = document.createDocumentFragment();
  items.forEach((it, i) => {
    const idx = offset + i;
    const isFree = canFreePreviewItem(it);
    const isLocked = Boolean(state.currentUser && !isActiveMember() && !isFree);
    const card = document.createElement('article');
    card.className = isLocked ? 'card is-vip-locked' : 'card';
    card.id = `card-${idx}`;

    const f = it.follower || {};
    const sizeStr = fmtBytes(it.totalSizeBytes);
    const fullDlUrl = it.fullDownloadUrl || `/api/download-full/${encodeURIComponent(it.documentId)}?user=${encodeURIComponent(f.username || 'stream')}`;

    const quickBtnsMarkup = isFree ? `
      <button type="button" class="btn-free-pill" id="btn-play-${idx}" onclick="playInline(${idx})" title="30 Saniye Ücretsiz İzle">
        <svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"></polygon></svg>
        30sn
      </button>
      <button type="button" class="btn btn-ghost btn-icon-sm" onclick="openModal(${idx})" title="Sinema Ön İzleme">
        <svg class="icon icon-sm" viewBox="0 0 24 24"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>
      </button>
    ` : (isLocked ? `
      <button type="button" class="btn-vip-pill" id="btn-play-${idx}" onclick="playInline(${idx})" title="VIP Üyelik Gerekir">
        <svg class="icon icon-sm" viewBox="0 0 24 24"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
        VIP
      </button>
    ` : `
      ${it.isLive && it.liveUrl ? `<a class="btn btn-danger-soft btn-icon-sm" href="${esc(it.liveUrl)}" target="_blank" rel="noopener" title="Canlı Yayını Platformda İzle"><svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg></a>` : ''}
      <button type="button" class="btn btn-primary btn-icon-sm" id="btn-play-${idx}" onclick="playInline(${idx})" title="Kart İçinde Oynat">
        <svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"></polygon></svg>
      </button>
      <button type="button" class="btn btn-ghost btn-icon-sm" onclick="openModal(${idx})" title="Sinema Modu">
        <svg class="icon icon-sm" viewBox="0 0 24 24"><polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/></svg>
      </button>
      <button type="button" class="btn btn-ghost btn-icon-sm" onclick="enqueueCardBackup(${idx}, this)" title="Kalıcı Buluta Yedekle (Telegram / Drive / S3)">
        <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
      </button>
      <a class="btn btn-ghost btn-icon-sm" href="${fullDlUrl}" onclick="if(!isActiveMember()){event.preventDefault();openVipModal('Video İndirmek İçin VIP Üyelik Gerekir','Ön izleme modundasınız. Tam yayınları indirmek için paketlerden birini seçin veya @esrabgaaa ile iletişime geçin.');return false;}" title="Tam Videoyu İndir (MP4)">
        <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
      </a>
    `);

    card.innerHTML = `
      <div class="thumb-wrap" id="thumb-${idx}">
        ${buildThumbMarkup(it, idx)}
      </div>

      <div class="card-footer">
        <div class="card-row">
          <div class="creator-trigger" onclick="quickProfile('${jsEsc(f.type || 'tiktok')}', '${jsEsc(f.username || '')}')" title="@${esc(f.username)} tüm arşivini aç">
            ${avatarMarkup(f.avatarUrl || it.previewUrl, f.username, 'av-34')}
            <div style="min-width:0">
              <div class="creator-handle">@${esc(f.username || 'unknown')}</div>
              <div class="card-subline">
                <span>${fmtDate(it.createdAt)}</span>
                <span>·</span>
                <span class="mono">${it.viewsCount || 0} izlenme</span>
                ${sizeStr ? `<span>·</span><span class="mono">${esc(sizeStr)}</span>` : ''}
              </div>
            </div>
          </div>

          <div class="card-quick-btns">
            ${quickBtnsMarkup}
          </div>
        </div>

        <div class="inline-bar" id="inline-bar-${idx}" style="display:none"></div>
      </div>
    `;
    frag.appendChild(card);
  });
  grid.appendChild(frag);
}

// ----------------------------------------------------------------------
// Video Player & Cinema Modal
// ----------------------------------------------------------------------
function destroyVideoPlayer(videoEl) {
  if (!videoEl) return;
  clearPreviewLimiter(videoEl);
  videoEl._playGen = (videoEl._playGen || 0) + 1;
  if (videoEl._decodeWatchdog) {
    clearTimeout(videoEl._decodeWatchdog);
    videoEl._decodeWatchdog = null;
  }
  const unmuteBtn = document.getElementById('btnModalUnmute');
  if (unmuteBtn && videoEl.id === 'modalVideo') unmuteBtn.style.display = 'none';
  try {
    videoEl.muted = true;
    videoEl.volume = 0;
  } catch (e) {}
  try { videoEl.pause(); } catch (e) {}
  if (videoEl._hls) {
    const h = videoEl._hls;
    videoEl._hls = null;
    try { h.stopLoad(); } catch (e) {}
    try { h.detachMedia(); } catch (e) {}
    try { h.destroy(); } catch (e) {}
  }
  videoEl.onerror = null;
  videoEl.onloadedmetadata = null;
  videoEl.oncanplay = null;
  videoEl.onvolumechange = null;
  try { videoEl.srcObject = null; } catch (e) {}
  videoEl.removeAttribute('src');
  try { videoEl.load(); } catch (e) {}
  ACTIVE_MEDIA_ELS.delete(videoEl);
}

function unmuteModalVideo() {
  const v = document.getElementById('modalVideo');
  const btn = document.getElementById('btnModalUnmute');
  if (v) {
    v.muted = false;
    v.volume = state.savedVolume || 1;
    v.play().catch(() => {});
  }
  if (btn) btn.style.display = 'none';
}

function playVideoSafe(videoEl, unmuteBtnEl = null) {
  if (!videoEl) return;
  const unmuteBtn = unmuteBtnEl || (videoEl.id === 'modalVideo' ? document.getElementById('btnModalUnmute') : null);
  if (unmuteBtn) unmuteBtn.style.display = 'none';
  const gen = videoEl._playGen;
  const p = videoEl.play();
  if (p && typeof p.catch === 'function') {
    p.catch(err => {
      if (videoEl._playGen !== gen) return;
      if (err && (err.name === 'NotAllowedError' || String(err).includes('interact'))) {
        try {
          videoEl.muted = true;
          videoEl.play().catch(() => {});
          if (unmuteBtn) {
            unmuteBtn.style.display = 'inline-flex';
            unmuteBtn.onclick = (ev) => {
              if (ev) ev.stopPropagation();
              try {
                videoEl.muted = false;
                videoEl.volume = state.savedVolume || 1;
                videoEl.play().catch(() => {});
              } catch (e) {}
              unmuteBtn.style.display = 'none';
            };
          }
        } catch (e) {}
      }
    });
  }
}

function stopAllMedia(exceptEl = null) {
  const allEls = new Set([
    ...Array.from(ACTIVE_MEDIA_ELS),
    ...Array.from(document.querySelectorAll('video, audio')),
  ]);
  allEls.forEach(el => {
    if (el && el !== exceptEl) destroyVideoPlayer(el);
  });
}

function prepareVideoForPlay(videoEl) {
  stopAllMedia(videoEl);
  if (!videoEl) return 0;
  ACTIVE_MEDIA_ELS.add(videoEl);
  const gen = (videoEl._playGen || 0) + 1;
  videoEl._playGen = gen;
  try {
    videoEl.muted = false;
    videoEl.volume = state.savedVolume;
  } catch (e) {}
  videoEl.onvolumechange = () => {
    if (!videoEl.muted && videoEl.volume > 0) {
      state.savedVolume = videoEl.volume;
      try { localStorage.setItem('sestompe_volume', String(state.savedVolume)); } catch (e) {}
    }
  };
  return gen;
}

function stopActiveInlineCard() {
  const prevIdx = state.activeInlineIdx;
  state.inlineReqSeq++;
  if (prevIdx < 0) return;
  state.activeInlineIdx = -1;
  const it = state.items[prevIdx];
  const card = document.getElementById(`card-${prevIdx}`);
  const thumb = document.getElementById(`thumb-${prevIdx}`);
  const bar = document.getElementById(`inline-bar-${prevIdx}`);
  const btn = document.getElementById(`btn-play-${prevIdx}`);
  if (card) card.classList.remove('playing');
  if (thumb) {
    const oldV = thumb.querySelector('video');
    if (oldV) destroyVideoPlayer(oldV);
    if (it) thumb.innerHTML = buildThumbMarkup(it, prevIdx);
  }
  if (bar) {
    bar.style.display = 'none';
    bar.innerHTML = '';
  }
  if (btn) {
    btn.disabled = false;
    const isFreePrev = canFreePreviewItem(it);
    btn.title = isFreePrev ? '30 Saniye Ücretsiz İzle' : 'Kart İçinde Oynat';
    btn.innerHTML = isFreePrev
      ? '<svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"></polygon></svg>30sn'
      : '<svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"></polygon></svg>';
    btn.onclick = () => playInline(prevIdx);
  }
}

function attachUnifiedHls(videoEl, docId, onReady, onFatalFallback) {
  return attachCustomHlsUrl(
    videoEl,
    `/api/playlist/${encodeURIComponent(docId)}.m3u8`,
    onReady,
    onFatalFallback,
    false,
    -1
  );
}

function attachCustomHlsUrl(videoEl, hlsUrl, onReady, onFatalFallback, isLive = false, startPos = -1) {
  destroyVideoPlayer(videoEl);
  const gen = prepareVideoForPlay(videoEl);

  if (window.Hls && Hls.isSupported()) {
    const hlsCfg = {
      enableWorker: true,
      lowLatencyMode: false,
      startFragPrefetch: true,
      backBufferLength: isLive ? 1800 : 60,
      maxBufferLength: isLive ? 18 : 20,
      maxMaxBufferLength: isLive ? 45 : 60,
      fragLoadingTimeOut: 20000,
      manifestLoadingTimeOut: 15000,
      startPosition: typeof startPos === 'number' ? startPos : -1,
    };
    if (isLive) {
      hlsCfg.liveSyncDurationCount = 3;
      hlsCfg.liveMaxLatencyDurationCount = 12;
    }
    const hls = new Hls(hlsCfg);
    videoEl._hls = hls;
    let netRetries = 0;

    hls.loadSource(hlsUrl);
    hls.attachMedia(videoEl);
    hls.on(Hls.Events.MANIFEST_PARSED, () => {
      if (videoEl._hls !== hls || videoEl._playGen !== gen) {
        try { hls.stopLoad(); hls.destroy(); } catch (e) {}
        return;
      }
      if (onReady) onReady();
      playVideoSafe(videoEl);
      if (isLive) {
        if (videoEl._decodeWatchdog) clearTimeout(videoEl._decodeWatchdog);
        videoEl._decodeWatchdog = setTimeout(() => {
          if (videoEl._hls === hls && videoEl._playGen === gen && videoEl.readyState >= 2 && videoEl.videoWidth === 0) {
            try { hls.stopLoad(); hls.destroy(); } catch (e) {}
            videoEl._hls = null;
            if (onFatalFallback) onFatalFallback();
          }
        }, 4500);
      }
    });
    hls.on(Hls.Events.ERROR, (_, data) => {
      if (videoEl._hls !== hls || videoEl._playGen !== gen) {
        try { hls.stopLoad(); hls.destroy(); } catch (e) {}
        return;
      }
      if (data.fatal) {
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR && netRetries < 2) {
          netRetries++;
          hls.startLoad();
        } else {
          try { hls.stopLoad(); hls.destroy(); } catch (e) {}
          videoEl._hls = null;
          if (onFatalFallback) onFatalFallback();
        }
      }
    });
    return;
  }

  videoEl.src = hlsUrl;
  if (onReady) onReady();
  playVideoSafe(videoEl);
}

async function fetchStreamData(docId) {
  const r = await fetch(`/api/video/${encodeURIComponent(docId)}`);
  const j = await r.json();
  if (!j.ok) {
    const err = new Error(j.error || 'Video çözümlenemedi');
    err.recordingInProgress = Boolean(j.recordingInProgress);
    throw err;
  }
  return j;
}

async function playInline(idx) {
  const it = state.items[idx];
  if (!it) return;
  const freePreview = canFreePreviewItem(it);
  if (!isActiveMember() && !freePreview) {
    openVipModal(
      'Yayın Oynatmak İçin VIP Üyelik Gerekir',
      'Ön izleme modundasınız. Keşfet bölümündeki ilk 6 arşivin 30 saniyelik ön gösterimini ücretsiz izleyebilir veya tam erişim için paket seçebilirsiniz (@esrabgaaa).'
    );
    return;
  }

  if (document.getElementById('modalBackdrop')?.classList.contains('open')) {
    closeModal();
  }
  if (state.activeInlineIdx !== -1 && state.activeInlineIdx !== idx) {
    stopActiveInlineCard();
  }
  stopAllMedia();
  const reqId = ++state.inlineReqSeq;
  state.activeInlineIdx = idx;
  if (isActiveMember()) recordWatchHistory(it);

  const card = document.getElementById(`card-${idx}`);
  const btn = document.getElementById(`btn-play-${idx}`);
  const thumb = document.getElementById(`thumb-${idx}`);
  const bar = document.getElementById(`inline-bar-${idx}`);
  if (card) card.classList.add('playing');

  if (btn) {
    btn.disabled = true;
    btn.title = 'Yükleniyor...';
  }

  try {
    if (freePreview) {
      const previewBaseUrl = `/api/explore/preview/${encodeURIComponent(it.documentId)}.mp4`;
      const v = document.createElement('video');
      v.className = 'card-video';
      v.controls = true;
      v.autoplay = true;
      v.preload = 'auto';
      v.playsInline = true;
      v.setAttribute('webkit-playsinline', 'true');
      v.poster = it.posterUrl || it.previewUrl;
      prepareVideoForPlay(v);

      const cdPill = document.createElement('span');
      cdPill.className = 'preview-countdown-pill';
      cdPill.textContent = '⏱ Ücretsiz Ön İzleme · 30sn';

      const loadingOv = createPreviewLoadingOverlay('30sn ön izleme hazırlanıyor...');
      const inlineUnmuteBtn = document.createElement('button');
      inlineUnmuteBtn.type = 'button';
      inlineUnmuteBtn.className = 'inline-unmute-pill';
      inlineUnmuteBtn.textContent = '🔇 Sesi Aç';

      const hideLoading = () => { loadingOv.style.display = 'none'; };
      const showLoading = () => { loadingOv.style.display = 'flex'; };
      v.addEventListener('canplay', hideLoading);
      v.addEventListener('loadeddata', hideLoading);
      v.addEventListener('playing', hideLoading);
      v.addEventListener('waiting', showLoading);

      let previewRetried = false;
      v.onerror = () => {
        if (reqId !== state.inlineReqSeq || state.activeInlineIdx !== idx) return;
        if (!previewRetried) {
          previewRetried = true;
          loadingOv.style.display = 'flex';
          setTimeout(() => {
            if (reqId !== state.inlineReqSeq || state.activeInlineIdx !== idx) return;
            v.src = `${previewBaseUrl}?retry=1`;
            playVideoSafe(v, inlineUnmuteBtn);
          }, 1200);
          return;
        }
        loadingOv.style.display = 'none';
        showToast('Ücretsiz ön izleme yüklenemedi. Tekrar deneyebilirsiniz.', true);
        let errOv = thumb.querySelector('.inline-preview-overlay');
        if (!errOv) {
          errOv = document.createElement('div');
          errOv.className = 'inline-preview-overlay';
          errOv.innerHTML = `
            <span class="badge badge-amber-soft">BAĞLANTI GECİKTİ</span>
            <h4>Ön İzleme Hazırlanamadı</h4>
            <p>İlk yükleme birkaç saniye sürebilir, tekrar deneyin.</p>
            <div class="preview-end-actions">
              <button type="button" class="btn btn-primary btn-xs" data-retry="1">Tekrar Dene</button>
              <button type="button" class="btn btn-xs" onclick="switchNav('pricing')">VIP Aç</button>
            </div>
          `;
          errOv.querySelector('[data-retry]')?.addEventListener('click', (ev) => {
            ev.stopPropagation();
            playInline(idx);
          });
          thumb.appendChild(errOv);
        }
      };

      v.src = previewBaseUrl;
      thumb.replaceChildren(v, cdPill, loadingOv, inlineUnmuteBtn);

      const showInlineEndOverlay = () => {
        if (reqId !== state.inlineReqSeq || state.activeInlineIdx !== idx) return;
        hideLoading();
        let ov = thumb.querySelector('.inline-preview-overlay');
        if (!ov) {
          ov = document.createElement('div');
          ov.className = 'inline-preview-overlay';
          ov.innerHTML = `
            <span class="badge badge-free-preview">30SN TAMAMLANDI</span>
            <h4>Ücretsiz Ön İzleme Bitti</h4>
            <p>Tam yayın için VIP paket seçin (200 / 700 / 900 / 2.000 ₺)</p>
            <div class="preview-end-actions">
              <button type="button" class="btn btn-xs" data-replay="1">Tekrar</button>
              <button type="button" class="btn btn-primary btn-xs" onclick="switchNav('pricing')">VIP Ol</button>
            </div>
          `;
          ov.querySelector('[data-replay]')?.addEventListener('click', (ev) => {
            ev.stopPropagation();
            ov.remove();
            if (v._resetPreviewLimit) v._resetPreviewLimit();
            playVideoSafe(v, inlineUnmuteBtn);
          });
          thumb.appendChild(ov);
        }
      };

      attachPreviewLimiter(v, {
        countdownEl: cdPill,
        onReachLimit: showInlineEndOverlay,
        limitSec: Number(it.freePreviewSeconds || 30),
      });
      playVideoSafe(v, inlineUnmuteBtn);
      if (btn) {
        btn.disabled = false;
        btn.title = 'Durdur';
        btn.innerHTML = '<svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="1"></rect></svg>';
        btn.onclick = () => stopActiveInlineCard();
      }
      if (bar) {
        bar.style.display = 'flex';
        bar.innerHTML = `<span class="badge badge-free-preview">Keşfet 30sn Ücretsiz</span><button type="button" class="btn btn-primary btn-xs" onclick="switchNav('pricing')">Tamamını Aç (VIP)</button>`;
      }
      return;
    }

    if (it.source === 'direct' && it.directVideoUrl) {
      const v = document.createElement('video');
      v.className = 'card-video';
      v.controls = true;
      v.autoplay = true;
      v.playsInline = true;
      v.poster = it.posterUrl || it.previewUrl;
      prepareVideoForPlay(v);
      v.src = it.directVideoUrl;
      v.onerror = () => {
        if (reqId !== state.inlineReqSeq || state.activeInlineIdx !== idx) return;
        showToast('Video akışı açılamadı veya sunucudan yüklenemedi.', true);
      };
      thumb.replaceChildren(v);
      playVideoSafe(v);
      if (btn) {
        btn.disabled = false;
        btn.title = 'Durdur';
        btn.innerHTML = '<svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="1"></rect></svg>';
        btn.onclick = () => stopActiveInlineCard();
      }
      bar.style.display = 'flex';
      bar.innerHTML = `<span class="badge badge-emerald">${it.cloudStream ? 'Bulut Arşiv MP4' : 'Kesin Kayıt MP4'}</span><a class="btn btn-xs" href="${esc(it.fullDownloadUrl || it.directVideoUrl)}">İndir</a>`;
      return;
    }

    const stream = it._stream || await fetchStreamData(it.documentId);
    if (reqId !== state.inlineReqSeq || state.activeInlineIdx !== idx) return;
    it._stream = stream;
    if (stream.exactDuration) it.totalDuration = Math.round(stream.exactDuration);

    const v = document.createElement('video');
    v.className = 'card-video';
    v.controls = true;
    v.autoplay = true;
    v.playsInline = true;
    v.poster = it.posterUrl || it.previewUrl;
    thumb.replaceChildren(v);

    if (btn) {
      btn.disabled = false;
      btn.title = 'Durdur';
      btn.innerHTML = '<svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="1"></rect></svg>';
      btn.onclick = () => stopActiveInlineCard();
    }

    attachUnifiedHls(v, it.documentId, () => {}, () => {
      if (reqId !== state.inlineReqSeq || state.activeInlineIdx !== idx) return;
      prepareVideoForPlay(v);
      v.src = stream.fullTranscodeUrl;
      v.play().catch(() => {});
    });

    let activeMode = 'hls';
    let activePart = -1;

    const renderBar = () => {
      bar.style.display = 'flex';
      bar.innerHTML = '';

      const bFull = document.createElement('button');
      bFull.className = 'btn btn-xs' + (activeMode === 'hls' ? ' btn-primary' : '');
      bFull.textContent = `Tam HLS (${fmtDuration(it.totalDuration)})`;
      bFull.onclick = () => {
        activeMode = 'hls';
        activePart = -1;
        attachUnifiedHls(v, it.documentId);
        renderBar();
      };
      bar.appendChild(bFull);

      if (stream.parts.length > 1) {
        stream.parts.forEach((p, pi) => {
          const b = document.createElement('button');
          b.className = 'btn btn-xs' + (activeMode === 'mp4' && activePart === pi ? ' btn-primary' : '');
          b.textContent = `P${p.part}`;
          b.onclick = () => {
            activeMode = 'mp4';
            activePart = pi;
            prepareVideoForPlay(v);
            v.src = p.url;
            v.play().catch(() => {});
            renderBar();
          };
          bar.appendChild(b);
        });
      }

      const bH264 = document.createElement('button');
      bH264.className = 'btn btn-xs' + (activeMode === 'transcode' ? ' btn-primary' : '');
      bH264.textContent = 'H.264';
      bH264.onclick = () => {
        activeMode = 'transcode';
        prepareVideoForPlay(v);
        v.src = stream.fullTranscodeUrl;
        v.play().catch(() => {});
        renderBar();
      };
      bar.appendChild(bH264);
    };
    renderBar();
  } catch (e) {
    if (reqId !== state.inlineReqSeq) return;
    stopActiveInlineCard();
    if (e.recordingInProgress) {
      openModal(idx);
      return;
    }
    showError(e.message);
  }
}

async function checkDirectLivePlay(platform, username, fresh = false) {
  try {
    const r = await fetch(`/api/direct/live-check?type=${encodeURIComponent(platform || 'tiktok')}&username=${encodeURIComponent(username || '')}${fresh ? '&fresh=1' : ''}`);
    return await r.json();
  } catch (e) {
    return null;
  }
}

function openModalCreatorProfile() {
  const it = state.items[state.activeModalIdx];
  const f = (it && it.follower) || state.activeLiveModalUser;
  if (!f || !f.username) return;
  closeModal();
  quickProfile(f.type || 'tiktok', f.username);
}

function showModalLiveWait(it, idx, message) {
  const box = document.getElementById('modalLiveWait');
  if (!box) return;
  const f = it.follower || {};
  const thumb = it.previewUrl || f.avatarUrl || '';
  const liveBtn = it.liveUrl
    ? `<a href="${esc(it.liveUrl)}" target="_blank" rel="noopener" class="btn btn-sm">Platformda Canlı İzle</a>`
    : '';
  box.innerHTML = `
    <span class="badge badge-live">CANLI KAYITTA · ${esc(fmtLiveAgo(it.createdAt))}</span>
    ${thumb ? `<img class="live-wait-thumb" src="${esc(thumb)}" alt="${esc(f.username || '')}" referrerpolicy="no-referrer" onerror="onThumbImgError(this, '${jsEsc(f.avatarUrl || '')}')">` : ''}
    <div style="font-size:16px;font-weight:800">@${esc(f.username || 'unknown')}</div>
    <p class="live-wait-desc">${esc(message || 'Bu yayın şu an bulut sunucuda kaydediliyor. İlk bölüm tamamlandığında veya yayın bittiğinde burada oynatılabilir.')}</p>
    <div class="live-wait-actions">
      <button type="button" class="btn btn-emerald btn-sm" onclick="startDirectRecord('${jsEsc(f.type || 'tiktok')}', '${jsEsc(f.username || '')}', this)">Şimdi Kesin Kaydet (FFmpeg)</button>
      ${liveBtn}
      <button type="button" class="btn btn-sm" onclick="closeModal(); quickProfile('${jsEsc(f.type || 'tiktok')}', '${jsEsc(f.username || '')}')">Yayıncı Arşivi</button>
      <button type="button" class="btn btn-primary btn-sm" onclick="openModal(${idx})">Tekrar Dene</button>
    </div>
  `;
  box.style.display = 'flex';
}

function openLiveDirectStreamModal(platform, username, lc) {
  if (!isActiveMember()) {
    openVipModal('Canlı Yayın İzlemek İçin VIP Üyelik Gerekir', 'Ön izleme modundasınız. Canlı yayınları izlemek için paketlerden birini seçin veya @esrabgaaa ile iletişime geçin.');
    return;
  }
  if (!lc || !lc.isLive || !lc.canDirectPlay) return;
  stopActiveInlineCard();
  stopAllMedia();
  const reqId = ++state.modalReqSeq;
  state.activeModalIdx = -1;
  state.activeModalStream = null;
  state.activePartIdx = -1;
  state.modalEngine = 'hls';
  state.activeLiveModalUser = { type: platform || 'tiktok', username: username || '' };

  const waitBox = document.getElementById('modalLiveWait');
  if (waitBox) {
    waitBox.style.display = 'none';
    waitBox.innerHTML = '';
  }
  document.getElementById('modalBackdrop').classList.add('open');

  const mPlat = document.getElementById('modalPlatform');
  mPlat.textContent = (platform || 'tiktok').toUpperCase();
  mPlat.className = `badge ${platformClass(platform)}`;
  document.getElementById('modalTitle').textContent = `@${username || 'unknown'}`;
  document.getElementById('modalDate').textContent = 'ŞU AN CANLI';
  document.getElementById('modalFullDownloadBtn').href = '#';

  const videoEl = document.getElementById('modalVideo');
  const fallbackToH264 = () => {
    if (reqId !== state.modalReqSeq || !document.getElementById('modalBackdrop').classList.contains('open')) return false;
    if (!lc.directStreamUrl) return false;
    prepareVideoForPlay(videoEl);
    videoEl.src = lc.directStreamUrl;
    videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
    playVideoSafe(videoEl);
    document.getElementById('modalStreamInfo').textContent = `CANLI (Evrensel H.264) · @${username || 'unknown'}`;
    return true;
  };
  if (lc.proxyHlsUrl) {
    attachCustomHlsUrl(
      videoEl,
      lc.proxyHlsUrl,
      () => {
        if (reqId !== state.modalReqSeq) return;
        videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
      },
      fallbackToH264,
      true,
      -1
    );
  } else if (lc.directStreamUrl) {
    prepareVideoForPlay(videoEl);
    videoEl.src = lc.directStreamUrl;
    videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
    playVideoSafe(videoEl);
  }

  document.getElementById('modalStreamInfo').textContent = lc.alreadyRecording
    ? `KAYDEDİLİYOR · CANLI İZLENİYOR · ${lc.viewerCount || 0} izleyici${lc.title ? ' · ' + lc.title : ''}`
    : `GERÇEK ZAMANLI CANLI · ${lc.viewerCount || 0} izleyici${lc.title ? ' · ' + lc.title : ''}`;
  document.getElementById('modalMetaInfo').innerHTML = `
    <span>Durum</span><strong>${lc.alreadyRecording ? 'FFMPEG KAYDEDİYOR' : 'CANLI YAYIN'}</strong>
    <span>İzleyici</span><strong>${lc.viewerCount || 0}</strong>
    <span>Kalite</span><strong>${esc(lc.quality || lc.streamKind || 'LIVE')}</strong>
  `;
  document.getElementById('modalPartsList').innerHTML = `
    <div style="display:flex;flex-direction:column;gap:8px">
      ${lc.alreadyRecording
        ? `<button type="button" class="btn btn-danger-soft btn-sm" style="width:100%" onclick="stopDirectRecord('${jsEsc(lc.recordingId || '')}', this); closeModal();">Kaydı Durdur &amp; MP4 Yap</button>`
        : `<button type="button" class="btn btn-emerald btn-sm" style="width:100%" onclick="startDirectRecord('${jsEsc(platform || 'tiktok')}', '${jsEsc(username || '')}', this)">Bu Yayını Şimdi Kesin Kaydet (FFmpeg)</button>`}
      ${lc.liveUrl ? `<a href="${esc(lc.liveUrl)}" target="_blank" rel="noopener" class="btn btn-sm" style="width:100%">Platformda Aç</a>` : ''}
    </div>
  `;
}

async function openModal(idx, seekSec = 0) {
  const it = state.items[idx];
  if (!it) return;
  const freePreview = canFreePreviewItem(it);
  if (!isActiveMember() && !freePreview) {
    openVipModal(
      'Yayın İzleme ve İndirme İçin VIP Üyelik Gerekir',
      'Ön izleme modundasınız. Keşfet bölümündeki ilk 6 arşivin 30 saniyelik ön gösterimini ücretsiz izleyebilir veya tam erişim için paket seçebilirsiniz (@esrabgaaa).'
    );
    return;
  }
  stopActiveInlineCard();
  stopAllMedia();
  const reqId = ++state.modalReqSeq;
  state.activeModalIdx = idx;
  state.activeModalStream = null;
  state.activeLiveModalUser = null;
  state.activePartIdx = -1;
  state.modalEngine = 'hls';
  state.pendingModalSeek = (!freePreview && Number(seekSec) > 0) ? Number(seekSec) : 0;
  if (isActiveMember()) recordWatchHistory(it);

  const modalVid = document.getElementById('modalVideo');
  const stageEl = document.querySelector('#modalBackdrop .player-stage');
  stageEl?.querySelectorAll('.preview-loading-overlay').forEach(el => el.remove());

  const prevOv = document.getElementById('modalPreviewOverlay');
  if (prevOv) {
    prevOv.style.display = 'none';
    prevOv.innerHTML = '';
  }
  const prevCd = document.getElementById('modalPreviewCountdown');
  if (prevCd) {
    prevCd.style.display = 'none';
    prevCd.textContent = '';
  }

  const dlWrap = document.getElementById('modalFullDownloadBtn')?.closest('div');
  if (dlWrap) dlWrap.style.display = freePreview ? 'none' : 'block';
  const engGroup = document.querySelector('#modalBackdrop .seg-group');
  if (engGroup) engGroup.style.display = freePreview ? 'none' : 'flex';
  const vSec = document.getElementById('modalVaultSection');
  if (vSec) vSec.style.display = freePreview ? 'none' : 'block';

  const waitBox = document.getElementById('modalLiveWait');
  if (waitBox) {
    waitBox.style.display = 'none';
    waitBox.innerHTML = '';
  }

  document.getElementById('modalBackdrop').classList.add('open');

  const f = it.follower || {};
  const mPlat = document.getElementById('modalPlatform');
  mPlat.textContent = (f.type || 'tiktok').toUpperCase();
  mPlat.className = `badge ${platformClass(f.type)}`;
  document.getElementById('modalTitle').textContent = `@${f.username || 'unknown'}`;
  document.getElementById('modalDate').textContent = fmtDate(it.createdAt);
  document.getElementById('modalStreamInfo').textContent = freePreview
    ? 'Keşfet 30sn ücretsiz ön izleme hazırlanıyor...'
    : 'Birleşik yayın başlatılıyor...';
  document.getElementById('modalPartsList').innerHTML = '<div style="color:var(--muted);font-size:12.5px">Yükleniyor...</div>';
  document.getElementById('modalFullDownloadBtn').href =
    it.fullDownloadUrl || `/api/download-full/${encodeURIComponent(it.documentId)}?user=${encodeURIComponent(f.username || 'stream')}`;

  const videoEl = document.getElementById('modalVideo');
  destroyVideoPlayer(videoEl);
  if (videoEl) {
    videoEl.dataset.fallbackTried = '';
    videoEl.onerror = () => {
      if (reqId !== state.modalReqSeq || (!videoEl.getAttribute('src') && !videoEl._hls)) return;
      const curIt = state.items[state.activeModalIdx];
      if (!curIt || curIt._freePreviewMode || curIt.source === 'direct' || state.modalEngine === 'transcode') return;
      if (videoEl.dataset.fallbackTried === curIt.documentId) return;
      videoEl.dataset.fallbackTried = curIt.documentId;
      showToast('Tarayıcı codec uyumsuzluğu tespit edildi — FFmpeg H.264 yayına geçiliyor...');
      switchModalEngine('transcode');
    };
    videoEl.onloadedmetadata = () => {
      if (reqId !== state.modalReqSeq) return;
      if (state.pendingModalSeek > 0) {
        const target = state.pendingModalSeek;
        state.pendingModalSeek = 0;
        try { videoEl.currentTime = target; } catch (e) {}
      }
    };
  }
  videoEl.poster = it.posterUrl || it.previewUrl;
  updateModalEngineButtons();
  if (!freePreview) renderModalVaultSection(it);

  if (freePreview) {
    it._freePreviewMode = true;
    const previewBaseUrl = `/api/explore/preview/${encodeURIComponent(it.documentId)}.mp4`;
    prepareVideoForPlay(videoEl);
    videoEl.preload = 'auto';
    videoEl.playsInline = true;
    videoEl.setAttribute('webkit-playsinline', 'true');

    const loadingOv = createPreviewLoadingOverlay('30sn ön izleme yükleniyor...');
    if (stageEl) stageEl.appendChild(loadingOv);
    const hideModalLoading = () => {
      if (loadingOv) loadingOv.style.display = 'none';
    };
    const showModalLoading = () => {
      if (reqId === state.modalReqSeq && loadingOv) loadingOv.style.display = 'flex';
    };
    videoEl.addEventListener('canplay', hideModalLoading, { once: false });
    videoEl.addEventListener('loadeddata', hideModalLoading, { once: false });
    videoEl.addEventListener('playing', hideModalLoading, { once: false });
    videoEl.addEventListener('waiting', showModalLoading, { once: false });

    let modalRetried = false;
    videoEl.onerror = () => {
      if (reqId !== state.modalReqSeq || !document.getElementById('modalBackdrop').classList.contains('open')) return;
      if (!modalRetried) {
        modalRetried = true;
        showModalLoading();
        document.getElementById('modalStreamInfo').textContent = 'Ön izleme yeniden deneniyor...';
        setTimeout(() => {
          if (reqId !== state.modalReqSeq || !document.getElementById('modalBackdrop').classList.contains('open')) return;
          videoEl.src = `${previewBaseUrl}?retry=1`;
          playVideoSafe(videoEl);
        }, 1200);
        return;
      }
      hideModalLoading();
      document.getElementById('modalStreamInfo').textContent =
        'Ücretsiz ön izleme yüklenemedi veya erişim sınırı aşıldı.';
      if (prevOv) {
        prevOv.innerHTML = `
          <span class="badge badge-amber-soft">BAĞLANTI GECİKTİ</span>
          <h3>Ön İzleme Hazırlanamadı</h3>
          <p>İlk açılış birkaç saniye sürebilir. Tekrar deneyebilir veya VIP paketleri inceleyebilirsiniz.</p>
          <div class="preview-end-actions">
            <button type="button" class="btn btn-primary btn-sm" id="btnRetryModalPreview">Tekrar Dene</button>
            <button type="button" class="btn btn-sm" onclick="closeModal(); switchNav('pricing');">VIP Paketler</button>
          </div>
        `;
        prevOv.style.display = 'flex';
        const rBtn = document.getElementById('btnRetryModalPreview');
        if (rBtn) rBtn.onclick = () => openModal(idx);
      }
      showToast('Ücretsiz ön izleme açılamadı.', true);
    };
    videoEl.src = previewBaseUrl;
    attachPreviewLimiter(videoEl, {
      countdownEl: document.getElementById('modalPreviewCountdown'),
      onReachLimit: () => showModalPreviewEndOverlay(videoEl),
      limitSec: Number(it.freePreviewSeconds || 30),
    });
    playVideoSafe(videoEl);
    document.getElementById('modalMetaInfo').innerHTML = `
      <span>Mod</span><strong>Keşfet 30sn Ücretsiz Ön İzleme</strong>
      <span>Tam Süre</span><strong>${fmtDuration(it.totalDuration)}</strong>
      <span>Boyut</span><strong>${fmtBytes(it.totalSizeBytes) || '-'}</strong>
      <span>Çözünürlük</span><strong>${it.width}×${it.height}</strong>
    `;
    document.getElementById('modalStreamInfo').textContent =
      `Keşfet Ücretsiz Ön İzleme · İlk ${Number(it.freePreviewSeconds || 30)} Saniye`;
    document.getElementById('modalPartsList').innerHTML = `
      <div class="part-item active" style="flex-direction:column;align-items:flex-start;gap:8px">
        <div style="font-weight:800;font-size:13px;color:var(--emerald-text)">30 Saniyelik Ücretsiz Ön İzleme Aktif</div>
        <div style="font-size:12px;color:var(--muted);line-height:1.45">
          Bu yayının tamamını, tüm bölümleri, HD indirmeyi ve 7/24 oto-kaydı açmak için VIP paket seçebilirsiniz.<br>
          Paketler: <b>1 Günlük 200 ₺ · 1 Aylık 700 ₺ · 3 Aylık 900 ₺ · 1 Yıllık 2.000 ₺</b>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;width:100%">
          <button type="button" class="btn btn-primary btn-xs" onclick="closeModal(); switchNav('pricing');">Paketler &amp; Siteden Yaz</button>
          <a href="https://t.me/esrabgaaa" target="_blank" rel="noopener" class="btn btn-xs btn-telegram">@esrabgaaa</a>
        </div>
      </div>
    `;
    return;
  }
  it._freePreviewMode = false;

  if (it.source === 'direct' && it.directVideoUrl) {
    prepareVideoForPlay(videoEl);
    videoEl.onerror = () => {
      if (reqId !== state.modalReqSeq || !document.getElementById('modalBackdrop').classList.contains('open')) return;
      document.getElementById('modalStreamInfo').textContent =
        'Video akışı açılamadı — bulut arşivden yanıt alınamadı veya tarayıcı codec desteklemiyor.';
      showToast('Video açılamadı: Lütfen tekrar deneyin veya MP4 olarak indirin.', true);
    };
    videoEl.src = it.directVideoUrl;
    videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
    playVideoSafe(videoEl);
    document.getElementById('modalMetaInfo').innerHTML = `
      <span>Kaynak</span><strong>${it.cloudStream ? 'Bulut Arşiv (Telegram MP4)' : 'Kesin Kayıt (FFmpeg MP4)'}</strong>
      <span>Süre</span><strong>${fmtDuration(it.totalDuration)}</strong>
      <span>Boyut</span><strong>${fmtBytes(it.totalSizeBytes) || '-'}</strong>
      <span>Çözünürlük</span><strong>${it.width}×${it.height}</strong>
    `;
    document.getElementById('modalStreamInfo').textContent =
      `${it.cloudStream ? 'Bulut Arşiv MP4' : 'Kesin Kayıt MP4'} · ${fmtDuration(it.totalDuration)} · ${fmtBytes(it.totalSizeBytes)}`;
    document.getElementById('modalPartsList').innerHTML = `
      <div class="part-item active">
        <div style="flex:1">
          <div style="font-weight:700;font-size:13px">${it.cloudStream ? 'Buluttan Tam MP4 Akışı' : 'Tam MP4 Kaydı'}</div>
          <div class="mono" style="font-size:11px;color:var(--muted)">${fmtDuration(it.totalDuration)} · ${fmtBytes(it.totalSizeBytes)}</div>
        </div>
        <button type="button" class="btn btn-emerald-soft btn-xs" onclick="enqueueDirectBackup('${jsEsc(it.directId || '')}', this)">Buluta Gönder</button>
      </div>
    `;
    return;
  }

  try {
    const stream = it._stream || await fetchStreamData(it.documentId);
    if (reqId !== state.modalReqSeq || state.activeModalIdx !== idx || !document.getElementById('modalBackdrop').classList.contains('open')) return;
    it._stream = stream;
    state.activeModalStream = stream;
    if (stream.exactDuration) it.totalDuration = Math.round(stream.exactDuration);

    attachUnifiedHls(
      videoEl,
      it.documentId,
      () => {
        if (reqId !== state.modalReqSeq) return;
        videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
      },
      () => {
        if (reqId !== state.modalReqSeq) return;
        switchModalEngine('transcode');
      }
    );

    document.getElementById('modalMetaInfo').innerHTML = `
      <span>Kayıt ID</span><strong>${esc(it.documentId)}</strong>
      <span>Toplam Süre</span><strong>${fmtDuration(it.totalDuration)} (${stream.parts.length} Part)</strong>
      <span>Boyut</span><strong>${fmtBytes(it.totalSizeBytes) || '-'}</strong>
      <span>Çözünürlük</span><strong>${it.width}×${it.height}</strong>
      <span>Görüntülenme</span><strong>${it.viewsCount || 0}</strong>
    `;
    document.getElementById('modalStreamInfo').textContent =
      `Tam Birleşik Yayın · ${fmtDuration(it.totalDuration)} (${stream.parts.length} Bölüm)`;
    renderModalParts();
  } catch (e) {
    if (reqId !== state.modalReqSeq || !document.getElementById('modalBackdrop').classList.contains('open')) return;
    if (e.recordingInProgress) {
      document.getElementById('modalStreamInfo').textContent = 'Doğrudan canlı yayın akışı aranıyor...';
      const lc = await checkDirectLivePlay(f.type || 'tiktok', f.username || '');
      if (reqId !== state.modalReqSeq || state.activeModalIdx !== idx || !document.getElementById('modalBackdrop').classList.contains('open')) return;

      if (lc && lc.isLive && lc.canDirectPlay && (lc.proxyHlsUrl || lc.directStreamUrl)) {
        let triedH264 = false;
        const switchLiveToH264 = () => {
          if (reqId !== state.modalReqSeq || state.activeModalIdx !== idx || !document.getElementById('modalBackdrop').classList.contains('open')) return;
          if (!triedH264 && lc.directStreamUrl) {
            triedH264 = true;
            prepareVideoForPlay(videoEl);
            videoEl.src = lc.directStreamUrl;
            videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
            playVideoSafe(videoEl);
            return;
          }
          showModalLiveWait(it, idx, e.message);
        };
        if (lc.proxyHlsUrl) {
          attachCustomHlsUrl(
            videoEl,
            lc.proxyHlsUrl,
            () => {
              if (reqId !== state.modalReqSeq) return;
              videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
            },
            switchLiveToH264,
            true,
            -1
          );
        } else {
          triedH264 = true;
          prepareVideoForPlay(videoEl);
          videoEl.src = lc.directStreamUrl;
          videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
          playVideoSafe(videoEl);
        }
        document.getElementById('modalStreamInfo').textContent = lc.alreadyRecording
          ? `KAYDEDİLİYOR · CANLI İZLENİYOR · ${lc.viewerCount || 0} izleyici${lc.title ? ' · ' + lc.title : ''}`
          : `CANLI İZLENİYOR · ${lc.viewerCount || 0} izleyici${lc.title ? ' · ' + lc.title : ''}`;
        document.getElementById('modalMetaInfo').innerHTML = `
          <span>Durum</span><strong>${lc.alreadyRecording ? 'FFMPEG KAYDEDİYOR' : 'GERÇEK ZAMANLI CANLI'}</strong>
          <span>İzleyici</span><strong>${lc.viewerCount || 0}</strong>
          <span>Kalite</span><strong>${esc(lc.quality || lc.streamKind || 'LIVE')}</strong>
          <span>Başlangıç</span><strong>${esc(fmtDate(it.createdAt))}</strong>
        `;
        document.getElementById('modalPartsList').innerHTML = `
          <div style="display:flex;flex-direction:column;gap:8px">
            ${lc.alreadyRecording
              ? `<button type="button" class="btn btn-danger-soft btn-sm" style="width:100%" onclick="stopDirectRecord('${jsEsc(lc.recordingId || '')}', this); closeModal();">Kaydı Durdur &amp; MP4 Yap</button>`
              : `<button type="button" class="btn btn-emerald btn-sm" style="width:100%" onclick="startDirectRecord('${jsEsc(f.type || 'tiktok')}', '${jsEsc(f.username || '')}', this)">Bu Yayını Şimdi Kesin Kaydet (FFmpeg)</button>`}
            ${lc.liveUrl ? `<a href="${esc(lc.liveUrl)}" target="_blank" rel="noopener" class="btn btn-sm" style="width:100%">Platformda Aç</a>` : ''}
            <div style="font-size:12px;color:var(--muted);line-height:1.5">
              Doğrudan ${esc((f.type || 'tiktok').toUpperCase())} canlı akışından oynatılıyor.
            </div>
          </div>
        `;
      } else {
        showModalLiveWait(it, idx, e.message);
        document.getElementById('modalStreamInfo').textContent = 'Bulut sunucuda canlı kaydediliyor...';
        document.getElementById('modalPartsList').innerHTML =
          '<div style="color:var(--muted);font-size:12.5px;line-height:1.5">Yayın şu an canlı kaydediliyor veya platform canlı akışı kapandı.</div>';
        document.getElementById('modalMetaInfo').innerHTML = `
          <span>Durum</span><strong>CANLI KAYITTA</strong>
          <span>Kayıt ID</span><strong>${esc(it.documentId)}</strong>
          <span>Başlangıç</span><strong>${esc(fmtDate(it.createdAt))}</strong>
        `;
      }
    } else {
      document.getElementById('modalStreamInfo').textContent = 'Hata: ' + e.message;
    }
  }
}

function setPlaybackSpeed(val) {
  const v = document.getElementById('modalVideo');
  if (v) v.playbackRate = Number(val) || 1;
}

function updateModalEngineButtons() {
  document.getElementById('btnModeHls').classList.toggle('active', state.modalEngine === 'hls');
  document.getElementById('btnModeMp4').classList.toggle('active', state.modalEngine === 'mp4');
  document.getElementById('btnModeTranscode').classList.toggle('active', state.modalEngine === 'transcode');
}

function seekModalTo(sec) {
  const v = document.getElementById('modalVideo');
  const s = Math.max(0, Number(sec) || 0);
  if (!v) return;
  const it = state.items[state.activeModalIdx];
  if (state.modalEngine !== 'hls' && it && it.source !== 'direct') {
    state.pendingModalSeek = s;
    switchModalEngine('hls');
    return;
  }
  if (v.readyState >= 1) {
    try { v.currentTime = s; } catch (e) {}
    v.play().catch(() => {});
  } else {
    state.pendingModalSeek = s;
  }
}

function renderModalParts() {
  const it = state.items[state.activeModalIdx];
  const stream = state.activeModalStream;
  if (!it || !stream) return;

  const wrap = document.getElementById('modalPartsList');
  wrap.innerHTML = '';

  const moments = Array.isArray(it.moments) ? it.moments : [];
  if (moments.length) {
    const f = it.follower || {};
    const mBlock = document.createElement('div');
    mBlock.style.marginBottom = '10px';
    mBlock.innerHTML = `
      <div style="font-size:11px;font-weight:700;color:var(--accent-text);text-transform:uppercase;letter-spacing:.05em;margin-bottom:6px">Bulunan Sahneler (${moments.length})</div>
      <div class="moment-tag-row">
        ${moments.slice(0, 8).map(m => {
          const st = Math.round(m.globalStart || 0);
          const en = Math.round(m.globalEnd || (st + 12));
          const clipUrl = `/api/clip-download/${encodeURIComponent(it.documentId)}?start=${st}&end=${en}&user=${encodeURIComponent(f.username || 'stream')}`;
          return `
            <span style="display:inline-flex;align-items:center;gap:4px">
              <button type="button" class="moment-tag-btn" onclick="seekModalTo(${st})">${esc(fmtDuration(st))} Atla</button>
              <a class="moment-clip-dl" href="${esc(clipUrl)}" title="Bu sahneyi MP4 klip olarak indir">Klip</a>
            </span>
          `;
        }).join('')}
      </div>
    `;
    wrap.appendChild(mBlock);
  }

  const fullDiv = document.createElement('div');
  fullDiv.className = 'part-item' + (state.modalEngine === 'hls' ? ' active' : '');
  fullDiv.innerHTML = `
    <div style="cursor:pointer;flex:1" onclick="switchModalEngine('hls')">
      <div style="font-weight:700;font-size:13px">Tam Birleşik Yayın</div>
      <div class="mono" style="font-size:11px;color:var(--muted)">${fmtDuration(it.totalDuration)} · ${stream.parts.length} Bölüm Kesintisiz</div>
    </div>
  `;
  wrap.appendChild(fullDiv);

  stream.parts.forEach((sp, i) => {
    const metaPart = (it.parts || [])[i] || {};
    const div = document.createElement('div');
    div.className = 'part-item' + (state.modalEngine === 'mp4' && i === state.activePartIdx ? ' active' : '');
    const dur = metaPart.duration ? fmtDuration(metaPart.duration) : '';
    const sz = metaPart.sizeBytes ? fmtBytes(metaPart.sizeBytes) : '';
    const res = (metaPart.width && metaPart.height) ? `${metaPart.width}×${metaPart.height}` : '';

    div.innerHTML = `
      <div style="cursor:pointer;flex:1" onclick="selectSingleModalPart(${i})">
        <div style="font-weight:700;font-size:13px">Bölüm ${sp.part}</div>
        <div class="mono" style="font-size:11px;color:var(--muted)">${[dur, res, sz].filter(Boolean).join(' · ') || 'MP4'}</div>
      </div>
      <a class="btn btn-xs" href="${sp.downloadUrl}">P${sp.part} İndir</a>
    `;
    wrap.appendChild(div);
  });
}

function selectSingleModalPart(partIdx) {
  const stream = state.activeModalStream;
  if (!stream || !stream.parts || !stream.parts.length) {
    showToast('Bölüm listesi henüz hazır değil.', true);
    return;
  }
  state.modalEngine = 'mp4';
  state.activePartIdx = partIdx;
  updateModalEngineButtons();
  renderModalParts();

  const part = stream.parts[partIdx] || stream.parts[0];
  const videoEl = document.getElementById('modalVideo');
  prepareVideoForPlay(videoEl);
  videoEl.src = part.url;
  videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
  videoEl.play().catch(() => {});
  document.getElementById('modalStreamInfo').textContent =
    `Bölüm ${part.part}/${stream.parts.length} (Direkt MP4)`;
}

function switchModalEngine(eng) {
  const it = state.items[state.activeModalIdx];
  if (!it) return;
  if (it.source === 'direct' && it.directVideoUrl) {
    showToast('Kesin kayıtlar doğrudan MP4 olarak oynatılır.');
    return;
  }
  if (eng === 'mp4' && (!state.activeModalStream || !state.activeModalStream.parts || !state.activeModalStream.parts.length)) {
    showToast('Bölümler henüz yüklenmedi.', true);
    return;
  }
  state.modalEngine = eng;
  updateModalEngineButtons();

  const videoEl = document.getElementById('modalVideo');
  if (eng === 'hls') {
    state.activePartIdx = -1;
    renderModalParts();
    attachUnifiedHls(videoEl, it.documentId, () => {
      videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
    }, () => {
      if (state.modalEngine === 'hls') switchModalEngine('transcode');
    });
    document.getElementById('modalStreamInfo').textContent = `Tam Birleşik Yayın · ${fmtDuration(it.totalDuration)}`;
  } else if (eng === 'mp4') {
    selectSingleModalPart(state.activePartIdx >= 0 ? state.activePartIdx : 0);
  } else if (eng === 'transcode') {
    state.activePartIdx = -1;
    renderModalParts();
    prepareVideoForPlay(videoEl);
    videoEl.src = `/api/transcode-full/${encodeURIComponent(it.documentId)}`;
    videoEl.playbackRate = Number(document.getElementById('selSpeed').value) || 1;
    videoEl.play().catch(() => {});
    document.getElementById('modalStreamInfo').textContent = `FFmpeg H.264 Tam Yayın · ${fmtDuration(it.totalDuration)}`;
  }
}

function togglePiP() {
  const v = document.getElementById('modalVideo');
  if (!v) return;
  if (document.pictureInPictureElement) {
    document.exitPictureInPicture().catch(() => {});
  } else if (v.requestPictureInPicture) {
    v.requestPictureInPicture().catch(() => {});
  }
}

function stepModal(delta) {
  const next = state.activeModalIdx + delta;
  if (next >= 0 && next < state.items.length) openModal(next);
}

function closeModal() {
  state.modalReqSeq++;
  state.pendingModalSeek = 0;
  state.activeModalStream = null;
  state.activeLiveModalUser = null;
  document.getElementById('modalBackdrop').classList.remove('open');
  document.querySelectorAll('#modalBackdrop .preview-loading-overlay').forEach(el => el.remove());
  const waitBox = document.getElementById('modalLiveWait');
  if (waitBox) {
    waitBox.style.display = 'none';
    waitBox.innerHTML = '';
  }
  const prevOv = document.getElementById('modalPreviewOverlay');
  if (prevOv) {
    prevOv.style.display = 'none';
    prevOv.innerHTML = '';
  }
  const prevCd = document.getElementById('modalPreviewCountdown');
  if (prevCd) {
    prevCd.style.display = 'none';
    prevCd.textContent = '';
  }
  stopAllMedia();
}

// ----------------------------------------------------------------------
// Cloud Auto-Recorder Logic (Zero PC Storage)
// ----------------------------------------------------------------------
async function loadTrackedCreators() {
  try {
    const r = await fetch('/api/cloud/tracked');
    const j = await r.json();
    if (j.ok) {
      state.tracked = j.items || [];
      renderSidebarWatchlist();
      renderCloudTrackedGrid();
      renderHomeTrackedStrip();
      updateHeroTrackButton();
    }
  } catch (e) {}
}

function renderSidebarWatchlist() {
  const wrap = document.getElementById('sidebarWatchlist');
  const badge = document.getElementById('navCloudCount');
  if (badge) badge.textContent = state.tracked.length;
  if (!wrap) return;

  if (!state.tracked.length) {
    wrap.innerHTML = `<div style="padding:10px;font-size:12px;color:var(--muted);line-height:1.5">Henüz oto-kayıt eklenmedi. Yayıncı adını girip buluta ekleyin.</div>`;
    return;
  }

  const ordered = [...state.tracked].sort((a, b) => {
    const fa = isFavoriteCreator(a.platform, a.username) ? 1 : 0;
    const fb = isFavoriteCreator(b.platform, b.username) ? 1 : 0;
    return fb - fa;
  });

  wrap.innerHTML = ordered.map(it => {
    const fav = isFavoriteCreator(it.platform, it.username);
    const autoOff = it.autoRecord === false;
    const dotCls = autoOff ? 'watchlist' : (it.isLive ? 'live' : (it.cloudStatus === 'recording' ? '' : 'watchlist'));
    return `
      <div class="watch-item" onclick="quickProfile('${jsEsc(it.platform)}', '${jsEsc(it.username)}')">
        <div class="watch-item-main">
          ${avatarMarkup(it.avatarUrl, it.username, 'av-28')}
          <div class="watch-meta">
            <div class="watch-user">${fav ? '<span style="color:var(--amber-text)">★</span> ' : ''}@${esc(it.username)}</div>
            <div class="watch-sub">${esc(it.platform)} · ${autoOff ? 'Duraklatıldı' : ((it.recordingsCount || 0) + ' kayıt')}</div>
          </div>
        </div>
        <span class="watch-status-dot ${dotCls}" title="${esc(it.statusMessage || '')}"></span>
      </div>
    `;
  }).join('');
}

function renderCloudTrackedGrid(force = false) {
  const grid = document.getElementById('cloudTrackedGrid');
  if (!grid) return;
  if (!state.tracked.length) {
    state._sigs.cloudTracked = 'empty';
    grid.innerHTML = `
      <div class="empty-state">
        <div style="font-size:15px;font-weight:700;color:var(--text);margin-bottom:6px">Takip listesi boş</div>
        <div>Yukarıdaki alana bir yayıncı adı yazıp "Bulutta Oto-Kayda Al" butonuna tıklayın. Bilgisayarınızda 0 MB yer kaplar.</div>
      </div>`;
    return;
  }

  const actList = (state.directStatus && state.directStatus.activeRecordings) || [];
  const liveMap = (state.directStatus && state.directStatus.trackedLiveMap) || {};
  const sig = JSON.stringify({
    t: state.tracked.map(x => [x.platform, x.username, x.autoRecord !== false, x.isLive, x.recordingsCount]),
    f: (state.favoriteCreators || []).map(x => [x.platform, x.username]),
    a: actList.map(a => [a.recordingId, a.elapsedSec, a.bytesWritten]),
    l: Object.keys(liveMap).map(k => [k, liveMap[k].isLive, liveMap[k].viewerCount]),
  });
  if (!force && state._sigs.cloudTracked === sig) return;
  state._sigs.cloudTracked = sig;

  grid.innerHTML = state.tracked.map(it => {
    const key = `${(it.platform || 'tiktok').toLowerCase()}:${(it.username || '').toLowerCase()}`;
    const dLive = liveMap[key] || null;
    const activeRec = actList.find(
      a => (a.platform || '').toLowerCase() === (it.platform || '').toLowerCase() && (a.username || '').toLowerCase() === (it.username || '').toLowerCase()
    );
    const isLiveNow = Boolean(activeRec || (dLive && dLive.isLive) || it.isLive);
    const autoRec = it.autoRecord !== false;
    const isFav = isFavoriteCreator(it.platform, it.username);
    const nick = (dLive && dLive.nickname) || it.nickname || it.username;
    const av = (dLive && dLive.avatarUrl) || it.avatarUrl || '';

    const isRec = it.cloudStatus === 'recording';
    const statusBadge = activeRec
      ? `<span class="badge badge-live">KAYDEDİLİYOR · ${esc(fmtDuration(activeRec.elapsedSec))} · ${esc(fmtBytes(activeRec.bytesWritten) || '0 MB')}</span>`
      : (!autoRec
        ? '<span class="badge badge-amber">Oto-Kayıt Duraklatıldı</span>'
        : (isRec
          ? '<span class="badge badge-emerald">7/24 Oto-Kayıt Aktif</span>'
          : '<span class="badge badge-amber">İzleme Listesi</span>'));
    const viewers = (dLive && dLive.viewerCount) ? ` (${dLive.viewerCount})` : '';
    const liveBadge = isLiveNow
      ? `<span class="badge badge-live">ŞU AN CANLI${viewers}</span>`
      : '<span class="badge">Çevrimdışı</span>';

    const actionRecBtn = activeRec
      ? `<button type="button" class="btn btn-danger-soft btn-xs" onclick="stopDirectRecord('${jsEsc(activeRec.recordingId)}', this)">Kaydı Durdur</button>
         <button type="button" class="btn btn-emerald btn-xs" onclick="openDirectActiveModal('${jsEsc(activeRec.recordingId)}')">Canlı İzle</button>`
      : `<button type="button" class="btn btn-emerald-soft btn-xs" onclick="startDirectRecord('${jsEsc(it.platform)}', '${jsEsc(it.username)}', this)">Şimdi Kaydet</button>`;

    return `
      <div class="cloud-card">
        <div class="cloud-card-top">
          <div class="cloud-card-user">
            ${avatarMarkup(av, it.username, 'av-44')}
            <div style="min-width:0">
              <div style="font-weight:700;font-size:14.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">@${esc(it.username)}</div>
              <div style="font-size:12px;color:var(--muted)">${esc(nick)} · <span style="text-transform:uppercase">${esc(it.platform)}</span></div>
            </div>
          </div>
          ${liveBadge}
        </div>

        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
          ${statusBadge}
          <span class="mono" style="font-size:12px;color:var(--muted)">${it.recordingsCount || 0} arşiv</span>
        </div>

        <div style="font-size:12px;color:var(--muted)">${esc((dLive && dLive.title) || it.statusMessage || '')}</div>

        <div class="cloud-card-actions">
          <button type="button" class="btn btn-primary btn-xs" onclick="quickProfile('${jsEsc(it.platform)}', '${jsEsc(it.username)}')">Arşivi Aç</button>
          ${actionRecBtn}
          <button type="button" class="rec-toggle-pill ${autoRec ? 'is-on' : 'is-off'}" onclick="toggleCreatorAutoRecord('${jsEsc(it.platform)}', '${jsEsc(it.username)}', ${autoRec ? 'false' : 'true'}, this)" title="Yayıncı için otomatik kaydı aç / duraklat">
            ${autoRec ? 'Oto-Kayıt: Açık' : 'Oto-Kayıt: Duraklatıldı'}
          </button>
          <button type="button" class="btn btn-xs fav-star-btn ${isFav ? 'is-fav' : ''}" onclick="toggleFavoriteCreator('${jsEsc(it.platform)}', '${jsEsc(it.username)}', '${jsEsc(nick)}', '${jsEsc(av)}', event)" title="Favori yayıncılara ekle / çıkar">
            ${isFav ? '★ Favori' : '☆ Favori'}
          </button>
          <button type="button" class="btn btn-xs" onclick="checkCreatorLive('${jsEsc(it.platform)}', '${jsEsc(it.username)}', this)">Canlı Kontrol</button>
          <button type="button" class="btn btn-danger-soft btn-xs" onclick="untrackCreator('${jsEsc(it.platform)}', '${jsEsc(it.username)}')">Kaldır</button>
        </div>
      </div>
    `;
  }).join('');
}

function parseCloudTargetInput() {
  const raw = document.getElementById('cloudUsername').value.trim();
  const smart = parseSmartInput(raw);
  const plat = smart.platform && raw.includes('http')
    ? smart.platform
    : document.getElementById('cloudPlatform').value;
  if (smart.platform && raw.includes('http')) {
    document.getElementById('cloudPlatform').value = smart.platform;
  }
  const clean = (smart.query || raw).trim().replace(/^@/, '');
  return { username: clean, platform: plat };
}

async function previewCloudCreator() {
  if (!isActiveMember()) {
    openVipModal('Yayıncı Takibi İçin VIP Üyelik Gerekir', 'Ön izleme modundasınız. Kişiye özel oto-kayıt ve canlı kontrol için paket seçin veya @esrabgaaa ile iletişime geçin.');
    return;
  }
  const { username, platform } = parseCloudTargetInput();
  if (!username) {
    showToast('Lütfen bir yayıncı kullanıcı adı veya link girin.', true);
    return;
  }
  const btn = document.getElementById('btnCloudCheckOnly');
  const box = document.getElementById('cloudPreviewBox');
  btn.disabled = true;
  btn.textContent = 'Aranıyor...';

  try {
    const r = await fetch('/api/cloud/check', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, type: platform }),
    });
    const j = await r.json();
    if (j.membershipRequired) {
      showMembershipRequired(j, 'Yayıncı Kontrolü İçin Üyelik Gerekir');
      return;
    }
    if (!j.ok) throw new Error(j.error || 'Kontrol başarısız');

    box.style.display = 'flex';
    if (!j.found || !j.user) {
      box.innerHTML = `
        <div style="font-size:13px;color:var(--muted)">
          <strong>@${esc(username)}</strong> (${esc(platform.toUpperCase())}) bulunamadı veya platform seçimi farklı. Yine de eklemeyi deneyebilirsiniz.
        </div>`;
      return;
    }

    const u = j.user;
    box.innerHTML = `
      <div style="display:flex;align-items:center;gap:12px">
        ${avatarMarkup(u.avatarUrl, u.username, 'av-44')}
        <div>
          <div style="font-weight:700;font-size:14.5px">@${esc(u.username)} <span class="badge ${platformClass(u.type)}" style="margin-left:6px">${esc(u.type.toUpperCase())}</span></div>
          <div style="font-size:12px;color:var(--muted)">${esc(u.nickname || u.username)} · Bulutta mevcut arşiv: <strong class="mono">${u.recordingsCount || 0}</strong></div>
        </div>
      </div>
      <div style="display:flex;gap:8px">
        <button type="button" class="btn btn-sm" onclick="quickProfile('${esc(u.type)}', '${esc(u.username)}')">Arşivini Gör</button>
        <button type="button" class="btn btn-emerald btn-sm" onclick="checkAndTrackCreator()">Onayla &amp; Bulutta Kayda Al</button>
      </div>
    `;
  } catch (e) {
    showToast(e.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Kullanıcıyı Kontrol Et';
  }
}

async function checkAndTrackCreator(overrideUser, overridePlat) {
  if (!isActiveMember()) {
    openVipModal('Kişiye Özel Oto-Kayıt İçin VIP Üyelik Gerekir', 'Yayıncıları size özel gizli oto-kayıt listesine eklemek için paket seçin veya @esrabgaaa ile iletişime geçin.');
    return;
  }
  const target = overrideUser
    ? { username: overrideUser.replace(/^@/, ''), platform: overridePlat || 'tiktok' }
    : parseCloudTargetInput();
  if (!target.username) {
    showToast('Lütfen bir yayıncı kullanıcı adı veya link girin.', true);
    return;
  }

  const btn = document.getElementById('btnCloudAddTrack');
  if (btn && !overrideUser) {
    btn.disabled = true;
    btn.textContent = 'Buluta Ekleniyor...';
  }

  try {
    const r = await fetch('/api/cloud/track', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: target.username, type: target.platform }),
    });
    const j = await r.json();
    if (j.membershipRequired) {
      showMembershipRequired(j, 'Oto-Kayıt İçin VIP Üyelik Gerekir');
      return;
    }
    if (!j.ok) throw new Error(j.error || 'Oto-kayıt eklenemedi');

    await loadTrackedCreators();
    if (!overrideUser) {
      document.getElementById('cloudUsername').value = '';
      document.getElementById('cloudPreviewBox').style.display = 'none';
    }
    const item = j.item || {};
    if (j.directRecording) {
      showToast(`@${target.username} şu an CANLI YAYINDA — FFmpeg canlı kaydı ANINDA başlatıldı!`);
      ensureDirectPolling();
      loadDirectStatus(false);
    } else {
      showToast(
        j.cloudSuccess
          ? `@${target.username} bulut oto-kayda alındı! PC kapalıyken bile sunucu otomatik kaydedecek.`
          : `@${target.username} takip listesine eklendi (${item.statusMessage || 'Bilgi'}).`
      );
      loadDirectStatus(false);
    }
  } catch (e) {
    showToast(e.message, true);
  } finally {
    if (btn && !overrideUser) {
      btn.disabled = false;
      btn.textContent = 'Bulutta Oto-Kayda Al';
    }
  }
}

async function untrackCreator(platform, username) {
  if (!isActiveMember()) {
    openVipModal('Üyelik Gerekli');
    return;
  }
  try {
    const r = await fetch('/api/cloud/untrack', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, type: platform }),
    });
    const j = await r.json();
    if (j.membershipRequired) {
      showMembershipRequired(j);
      return;
    }
    if (j.ok) {
      await loadTrackedCreators();
      showToast(`@${username} oto-kayıt listesinden çıkarıldı.`);
    }
  } catch (e) {
    showToast(e.message, true);
  }
}

async function checkCreatorLive(platform, username, btnEl) {
  if (!isActiveMember()) {
    openVipModal('Canlı Kontrol İçin VIP Üyelik Gerekir');
    return;
  }
  const orig = btnEl ? btnEl.textContent : '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = 'Kontrol...';
  }
  try {
    const r = await fetch('/api/cloud/check-live', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, type: platform }),
    });
    const j = await r.json();
    if (j.membershipRequired) {
      showMembershipRequired(j);
      return;
    }
    if (!j.ok) throw new Error(j.error || 'Canlı kontrol hatası');
    await loadTrackedCreators();
    showToast(
      j.isLive
        ? `@${username} ŞU AN CANLI YAYINDA! (${j.recordingsCount || 0} arşiv kaydı)`
        : `@${username} şu an çevrimdışı. (${j.recordingsCount || 0} arşiv kaydı)`
    );
    return j;
  } catch (e) {
    showToast(e.message, true);
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = orig;
    }
  }
}

async function refreshAllTrackedLive() {
  for (const it of state.tracked) {
    await checkCreatorLive(it.platform, it.username, null);
  }
}

async function quickTrackFromProfile() {
  if (!isActiveMember()) {
    openVipModal('Kişiye Özel Oto-Kayıt İçin VIP Üyelik Gerekir', 'Ön izleme modundasınız. Yayıncıları gizli oto-kayda almak için paket seçin veya @esrabgaaa ile iletişime geçin.');
    return;
  }
  const p = state.currentProfile;
  if (!p || !p.username) return;
  const btn = document.getElementById('btnHeroCloudTrack');
  btn.disabled = true;
  if (isCreatorTracked(p.type, p.username)) {
    await untrackCreator(p.type, p.username);
  } else {
    await checkAndTrackCreator(p.username, p.type);
  }
  btn.disabled = false;
  updateHeroTrackButton();
}

async function quickCheckLiveFromProfile() {
  if (!isActiveMember()) {
    openVipModal('Canlı Yayın Kontrolü İçin VIP Üyelik Gerekir', 'Ön izleme modundasınız. Anlık canlı kontrol ve yayın izlemek için paket seçin veya @esrabgaaa ile iletişime geçin.');
    return;
  }
  const p = state.currentProfile;
  if (!p || !p.username) return;
  const btn = document.getElementById('btnHeroCheckLive');
  if (btn) btn.disabled = true;
  try {
    const [cloudRes, directRes] = await Promise.all([
      checkCreatorLive(p.type, p.username, btn).catch(() => null),
      checkDirectLivePlay(p.type, p.username, true).catch(() => null),
    ]);
    state.currentProfileLive = directRes;
    const isLive = Boolean((directRes && directRes.isLive) || (cloudRes && cloudRes.isLive));
    const badge = document.getElementById('profLiveBadge');
    if (badge) {
      badge.style.display = isLive ? 'inline-flex' : 'none';
      if (directRes && directRes.isLive) {
        badge.textContent = directRes.alreadyRecording
          ? 'CANLI KAYDEDİLİYOR'
          : `ŞU AN CANLI · ${directRes.viewerCount || 0} izleyici`;
      }
    }
    document.getElementById('profAvatarWrap').classList.toggle('is-live', isLive);
    const watchBtn = document.getElementById('btnHeroWatchLive');
    if (watchBtn) watchBtn.style.display = (directRes && directRes.isLive && directRes.canDirectPlay) ? 'inline-flex' : 'none';
    if (directRes && directRes.isLive) {
      showToast(
        directRes.alreadyRecording
          ? `@${p.username} şu an canlı yayında ve FFmpeg ile KAYDEDİLİYOR!`
          : `@${p.username} ŞU AN CANLI! (${directRes.viewerCount || 0} izleyici) — Canlı İzle veya Şimdi Kesin Kaydet'e basın.`
      );
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

function quickDirectRecordFromProfile() {
  const p = state.currentProfile;
  if (!p || !p.username) return;
  startDirectRecord(p.type || 'tiktok', p.username, document.getElementById('btnHeroDirectRecord'));
}

// ----------------------------------------------------------------------
// Direct Guaranteed Live Recorder (7/24 FFmpeg Capture & Live Watch)
// ----------------------------------------------------------------------
async function loadDirectStatus(forceHydrate = false) {
  try {
    const r = await fetch('/api/direct/status');
    const j = await r.json();
    if (!j.ok) return;

    const prevFinCount = (state.directStatus?.finishedRecordings || []).length;
    const prevActCount = (state.directStatus?.activeRecordings || []).length;
    state.directStatus = j;
    const act = j.activeRecordings || [];
    const fin = j.finishedRecordings || [];

    const dot = document.getElementById('navCloudLiveDot');
    if (dot) dot.style.display = act.length > 0 ? 'inline-block' : 'none';

    const scanTxt = document.getElementById('directScanStatusTxt');
    if (scanTxt) {
      scanTxt.textContent = `Aktif FFmpeg Kaydı: ${act.length} · Tamamlanan: ${fin.length} · ${j.lastScanAt ? 'Son canlı kontrol: ' + fmtDate(j.lastScanAt) : 'Otomatik canlı kontrol hazır'}`;
    }

    const storageEl = document.getElementById('directStoragePath');
    if (storageEl) {
      const ds = (state.vaultStatus && state.vaultStatus.enabledDestinations) ? state.vaultStatus.enabledDestinations : [];
      const cloudNote = ds.length
        ? `Bulut Aktarımı Aktif (${ds.join(', ').toUpperCase()})`
        : 'Bulut henüz kapalı — videolar sunucu diskinde tutulur (Kalıcı Arşiv sekmesinden Telegram/Drive açabilirsiniz)';
      storageEl.innerHTML = `Kayıt Klasörü: <code class="mono">${esc(j.recordingsDir || './recordings')}</code> · ${esc(cloudNote)}`;
    }

    if (forceHydrate || !state.directFormHydrated) {
      const cfg = j.config || {};
      const chkAuto = document.getElementById('directAutoChk');
      const selInt = document.getElementById('directIntervalSel');
      const selConc = document.getElementById('directMaxConcSel');
      const chkDel = document.getElementById('directDeleteAfterVaultChk');
      if (chkAuto) chkAuto.checked = cfg.auto_record_enabled !== false;
      if (selInt) selInt.value = String(cfg.scan_interval_sec || 8);
      if (selConc) selConc.value = String(cfg.max_concurrent ?? 0);
      if (chkDel) chkDel.checked = Boolean(cfg.delete_local_after_vault);
      state.directFormHydrated = true;
    }

    if (state.mode === 'home') {
      renderHomeFavCreatorsStrip();
      renderHomeActiveDirectGrid(act);
      renderHomeFinishedDirectGrid(fin);
    }
    if (state.mode === 'cloud') {
      renderDirectActiveList(act);
      renderDirectFinishedGrid(fin);
      renderDirectLogs(j.logs || []);
      renderCloudTrackedGrid();
    }

    if (prevActCount > 0 && fin.length > prevFinCount) {
      showToast('Canlı kayıt tamamlandı ve MP4 olarak eklendi!');
      if (
        state.mode === 'profile'
        && state.currentProfile
        && fin[0]
        && (fin[0].username || '').toLowerCase() === (state.currentProfile.username || '').toLowerCase()
      ) {
        loadProfile(state.currentProfile.username, state.currentProfile.type, true);
      }
    }

    if (act.length > 0) {
      ensureDirectPolling();
    } else if (state.mode !== 'cloud' && state.directPollTimer) {
      clearInterval(state.directPollTimer);
      state.directPollTimer = null;
    }
  } catch (e) {}
}

function _updateActiveCardsInPlace(container, actList) {
  const existing = Array.from(container.querySelectorAll('.direct-active-card[data-rec-id]'));
  const existingIds = existing.map(el => el.dataset.recId);
  const nextIds = (actList || []).map(r => r.recordingId);
  if (existingIds.length !== nextIds.length || existingIds.some((id, i) => id !== nextIds[i])) {
    return false;
  }
  actList.forEach((r, idx) => {
    const card = existing[idx];
    const elEl = card.querySelector('[data-metric="elapsed"]');
    const elBytes = card.querySelector('[data-metric="bytes"]');
    const elSegs = card.querySelector('[data-metric="segs"]');
    const elBit = card.querySelector('[data-metric="bitrate"]');
    if (elEl) elEl.textContent = fmtDuration(r.elapsedSec);
    if (elBytes) elBytes.textContent = fmtBytes(r.bytesWritten) || '0 MB';
    if (elSegs) elSegs.textContent = `${r.segmentsCount || 0} Parça`;
    if (elBit) elBit.textContent = `${r.segmentsCount || 0} Parça (${r.bitrateKbps || 0} kbps)`;
  });
  return true;
}

function renderHomeActiveDirectGrid(actList) {
  const sec = document.getElementById('homeActiveDirectSection');
  const grid = document.getElementById('homeActiveDirectGrid');
  if (!sec || !grid) return;
  if (!actList || !actList.length) {
    sec.style.display = 'none';
    grid.innerHTML = '';
    return;
  }
  sec.style.display = 'block';
  if (_updateActiveCardsInPlace(grid, actList)) return;

  const tsBust = Math.floor(Date.now() / 15000);
  grid.innerHTML = actList.map(r => `
    <div class="direct-active-card" data-rec-id="${esc(r.recordingId)}">
      <div class="direct-active-top">
        <img class="direct-active-thumb" src="${esc(r.thumbUrl)}?t=${tsBust}" alt="${esc(r.username)}" referrerpolicy="no-referrer"
             onerror="onThumbImgError(this, '${jsEsc(r.avatarUrl || '')}')">
        <div style="min-width:0;flex:1">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <strong>@${esc(r.username)}</strong>
            <span class="badge ${platformClass(r.platform)}">${esc((r.platform || 'tiktok').toUpperCase())}</span>
            <span class="badge badge-live">KAYDEDİLİYOR</span>
          </div>
          <div style="font-size:12px;color:var(--muted);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
            ${esc(r.title || r.nickname || 'Canlı Yayın')}
          </div>
        </div>
      </div>
      <div class="direct-metrics-row">
        <span>Süre: <strong data-metric="elapsed">${fmtDuration(r.elapsedSec)}</strong></span>
        <span>·</span>
        <span>Yazılan: <strong data-metric="bytes">${fmtBytes(r.bytesWritten) || '0 MB'}</strong></span>
        <span>·</span>
        <span data-metric="segs">${r.segmentsCount || 0} Parça</span>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button type="button" class="btn btn-primary btn-xs" onclick="openDirectActiveModal('${jsEsc(r.recordingId)}')">Anlık İzle</button>
        <button type="button" class="btn btn-xs" onclick="quickProfile('${jsEsc(r.platform)}', '${jsEsc(r.username)}')">Profil</button>
        <button type="button" class="btn btn-danger-soft btn-xs" onclick="stopDirectRecord('${jsEsc(r.recordingId)}', this)">Durdur &amp; MP4 Yap</button>
      </div>
    </div>
  `).join('');
}

function renderHomeFinishedDirectGrid(finList) {
  const sec = document.getElementById('homeFinishedDirectSection');
  const grid = document.getElementById('homeFinishedDirectGrid');
  const badge = document.getElementById('homeFinishedDirectBadge');
  if (!sec || !grid) return;
  if (!finList || !finList.length) {
    state._sigs.homeFin = 'empty';
    sec.style.display = 'none';
    grid.innerHTML = '';
    if (badge) badge.textContent = '0 Video';
    return;
  }
  const top8 = finList.slice(0, 8);
  const sig = JSON.stringify(top8.map(it => [it.recordingId, it.sizeBytes, isDocBackedUp(it.documentId), it.hasLocalFile !== false, Boolean(it.hasCloudStream || state.ledgerMap[it.documentId]?.telegram?.ok)])) + '|' + finList.length;
  if (state._sigs.homeFin === sig) return;
  state._sigs.homeFin = sig;

  sec.style.display = 'block';
  if (badge) badge.textContent = `${finList.length} Video`;
  grid.innerHTML = top8.map(it => {
    const thumb = it.thumbUrl || it.avatarUrl || '';
    const backed = isDocBackedUp(it.documentId);
    const hasLocal = it.hasLocalFile !== false;
    const hasCloud = Boolean(it.hasCloudStream || state.ledgerMap[it.documentId]?.telegram?.ok);
    const canPlay = hasLocal || hasCloud;
    const driveUrl = (state.ledgerMap[it.documentId]?.gdrive?.webViewLink) || '';
    return `
      <article class="card">
        <div class="thumb-wrap" onclick="openDirectFinishedModal('${jsEsc(it.recordingId)}')" style="cursor:pointer">
          ${thumb ? `<img class="thumb-img" src="${esc(thumb)}" alt="${esc(it.username)}" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="onThumbImgError(this, '${jsEsc(it.avatarUrl || '')}')">` : ''}
          <div class="thumb-scrim"></div>
          <div class="badge-tl">
            <span class="badge ${platformClass(it.platform)}">${esc((it.platform || 'tiktok').toUpperCase())}</span>
            <span class="badge badge-emerald">${hasLocal ? 'Kesin Kayıt' : (hasCloud ? 'Telegram Bulut' : 'Bulutta Arşivli')}</span>
            ${backed && hasLocal ? '<span class="badge badge-emerald">Yedekli</span>' : ''}
          </div>
          <div class="badge-bl"><span class="badge badge-mono">${esc(fmtBytes(it.sizeBytes) || '-')}</span></div>
          <div class="badge-br"><span class="badge badge-mono">${fmtDuration(it.duration)}</span></div>
        </div>
        <div class="card-footer">
          <div class="card-row">
            <div class="creator-trigger" onclick="quickProfile('${jsEsc(it.platform)}', '${jsEsc(it.username)}')">
              ${avatarMarkup(it.avatarUrl || thumb, it.username, 'av-34')}
              <div style="min-width:0">
                <div class="creator-handle">@${esc(it.username)}</div>
                <div class="card-subline"><span>${esc(it.title ? it.title + ' · ' : '')}${fmtDate(it.createdAt)}</span></div>
              </div>
            </div>
            <div class="card-quick-btns">
              ${canPlay ? `
                <button type="button" class="btn btn-primary btn-icon-sm" onclick="openDirectFinishedModal('${jsEsc(it.recordingId)}')" title="İzle">
                  <svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"></polygon></svg>
                </button>
                <a class="btn btn-icon-sm" href="${esc(it.downloadUrl)}" title="MP4 İndir">
                  <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
                </a>
                ${hasLocal && !backed ? `
                  <button type="button" class="btn btn-icon-sm" onclick="enqueueDirectBackup('${jsEsc(it.recordingId)}', this)" title="Telegram/Drive/S3 Yedekle">
                    <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
                  </button>
                ` : ''}
              ` : (driveUrl ? `<a class="btn btn-emerald-soft btn-xs" href="${esc(driveUrl)}" target="_blank" rel="noopener">Drive Aç</a>` : '')}
            </div>
          </div>
        </div>
      </article>
    `;
  }).join('');
}

function ensureDirectPolling() {
  if (state.directPollTimer) return;
  state.directPollTimer = setInterval(() => {
    if (document.hidden) return;
    loadDirectStatus(false);
  }, 4000);
}

function renderDirectActiveList(actList) {
  const wrap = document.getElementById('directActiveList');
  const badge = document.getElementById('directActiveBadge');
  if (badge) {
    badge.textContent = `${actList.length} Aktif`;
    badge.className = actList.length > 0 ? 'badge badge-live' : 'badge';
  }
  if (!wrap) return;
  if (!actList.length) {
    wrap.innerHTML = '<div style="font-size:12.5px;color:var(--muted)">Şu anda FFmpeg ile kaydedilen aktif canlı yayın yok. Takip ettiğiniz yayıncılar canlı açtığında burada otomatik olarak başlar.</div>';
    return;
  }
  if (_updateActiveCardsInPlace(wrap, actList)) return;

  const tsBust = Math.floor(Date.now() / 15000);
  wrap.innerHTML = actList.map(r => `
    <div class="direct-active-card" data-rec-id="${esc(r.recordingId)}">
      <div class="direct-active-top">
        <img class="direct-active-thumb" src="${esc(r.thumbUrl)}?t=${tsBust}" alt="${esc(r.username)}" referrerpolicy="no-referrer"
             onerror="onThumbImgError(this, '${jsEsc(r.avatarUrl || '')}')">
        <div style="min-width:0;flex:1">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <strong>@${esc(r.username)}</strong>
            <span class="badge ${platformClass(r.platform)}">${esc(r.platform.toUpperCase())}</span>
            <span class="badge badge-live">KAYDEDİLİYOR</span>
          </div>
          <div style="font-size:12px;color:var(--muted);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">
            ${esc(r.title || r.nickname || 'Canlı Yayın')}
          </div>
        </div>
      </div>
      <div class="direct-metrics-row">
        <span>Süre: <strong data-metric="elapsed">${fmtDuration(r.elapsedSec)}</strong></span>
        <span>·</span>
        <span>Yazılan: <strong data-metric="bytes">${fmtBytes(r.bytesWritten) || '0 MB'}</strong></span>
        <span>·</span>
        <span data-metric="bitrate">${r.segmentsCount || 0} Parça (${r.bitrateKbps || 0} kbps)</span>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button type="button" class="btn btn-primary btn-xs" onclick="openDirectActiveModal('${jsEsc(r.recordingId)}')">Kayıttan Canlı İzle</button>
        <button type="button" class="btn btn-danger-soft btn-xs" onclick="stopDirectRecord('${jsEsc(r.recordingId)}', this)">Durdur &amp; MP4 Yap</button>
      </div>
    </div>
  `).join('');
}

function renderDirectFinishedGrid(finList) {
  const grid = document.getElementById('directFinishedGrid');
  const badge = document.getElementById('directFinishedBadge');
  if (badge) badge.textContent = `${finList.length} Video`;
  if (!grid) return;
  if (!finList.length) {
    state._sigs.directFin = 'empty';
    grid.innerHTML = '<div style="font-size:12.5px;color:var(--muted);grid-column:1/-1">Henüz tamamlanmış kesin kayıt yok.</div>';
    return;
  }

  const sig = JSON.stringify(finList.map(it => [it.recordingId, it.sizeBytes, isDocBackedUp(it.documentId), it.hasLocalFile !== false, Boolean(it.hasCloudStream || state.ledgerMap[it.documentId]?.telegram?.ok)]));
  if (state._sigs.directFin === sig) return;
  state._sigs.directFin = sig;

  grid.innerHTML = finList.map(it => {
    const thumb = it.thumbUrl || it.avatarUrl || '';
    const backed = isDocBackedUp(it.documentId);
    const hasLocal = it.hasLocalFile !== false;
    const hasCloud = Boolean(it.hasCloudStream || state.ledgerMap[it.documentId]?.telegram?.ok);
    const canPlay = hasLocal || hasCloud;
    const driveUrl = (state.ledgerMap[it.documentId]?.gdrive?.webViewLink) || '';
    return `
      <article class="card">
        <div class="thumb-wrap" onclick="openDirectFinishedModal('${jsEsc(it.recordingId)}')" style="cursor:pointer">
          ${thumb ? `<img class="thumb-img" src="${esc(thumb)}" alt="${esc(it.username)}" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="onThumbImgError(this, '${jsEsc(it.avatarUrl || '')}')">` : ''}
          <div class="thumb-scrim"></div>
          <div class="badge-tl">
            <span class="badge ${platformClass(it.platform)}">${esc((it.platform || 'tiktok').toUpperCase())}</span>
            <span class="badge badge-emerald">${hasLocal ? 'Kesin Kayıt' : (hasCloud ? 'Telegram Bulut' : 'Bulutta Arşivli')}</span>
            ${backed && hasLocal ? '<span class="badge badge-emerald">Yedekli</span>' : ''}
          </div>
          <div class="badge-bl"><span class="badge badge-mono">${esc(fmtBytes(it.sizeBytes) || '-')}</span></div>
          <div class="badge-br"><span class="badge badge-mono">${fmtDuration(it.duration)}</span></div>
        </div>
        <div class="card-footer">
          <div class="card-row">
            <div class="creator-trigger" onclick="quickProfile('${jsEsc(it.platform)}', '${jsEsc(it.username)}')">
              ${avatarMarkup(it.avatarUrl || thumb, it.username, 'av-34')}
              <div style="min-width:0">
                <div class="creator-handle">@${esc(it.username)}</div>
                <div class="card-subline"><span>${esc(it.title ? it.title + ' · ' : '')}${fmtDate(it.createdAt)}</span></div>
              </div>
            </div>
            <div class="card-quick-btns">
              ${canPlay ? `
                <button type="button" class="btn btn-primary btn-icon-sm" onclick="openDirectFinishedModal('${jsEsc(it.recordingId)}')" title="İzle">
                  <svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"></polygon></svg>
                </button>
                <a class="btn btn-icon-sm" href="${esc(it.downloadUrl)}" title="MP4 İndir">
                  <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
                </a>
                ${hasLocal && !backed ? `
                  <button type="button" class="btn btn-icon-sm" onclick="enqueueDirectBackup('${jsEsc(it.recordingId)}', this)" title="Telegram/Drive/S3 Yedekle">
                    <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
                  </button>
                ` : ''}
              ` : (driveUrl ? `<a class="btn btn-emerald-soft btn-xs" href="${esc(driveUrl)}" target="_blank" rel="noopener">Drive Aç</a>` : '')}
              <button type="button" class="btn btn-danger-soft btn-icon-sm" onclick="deleteDirectRecord('${jsEsc(it.recordingId)}', this)" title="Sil">
                <svg class="icon icon-sm" viewBox="0 0 24 24"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
              </button>
            </div>
          </div>
        </div>
      </article>
    `;
  }).join('');
}

function renderDirectLogs(logs) {
  const el = document.getElementById('directLogs');
  if (!el) return;
  if (!logs.length) {
    state._sigs.directLogs = 'empty';
    el.textContent = 'Henüz kayıt günlüğü yok.';
    return;
  }
  const sig = `${logs.length}:${logs[0].ts}:${logs[0].msg}`;
  if (state._sigs.directLogs === sig) return;
  state._sigs.directLogs = sig;
  el.innerHTML = logs.map(l => `
    <div class="vault-log-line ${esc(l.level)}">[${esc((l.ts || '').slice(11, 19))}] ${esc(l.msg)}</div>
  `).join('');
}

async function saveDirectConfig() {
  const payload = {
    auto_record_enabled: Boolean(document.getElementById('directAutoChk')?.checked),
    scan_interval_sec: Number(document.getElementById('directIntervalSel')?.value || 8),
    max_concurrent: Number(document.getElementById('directMaxConcSel')?.value ?? 0),
    delete_local_after_vault: Boolean(document.getElementById('directDeleteAfterVaultChk')?.checked),
  };
  const r = await fetch('/api/direct/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const j = await r.json();
  if (j.ok) showToast('Kesin kayıt ayarları kaydedildi.');
}

async function backupAllDirectRecordings(btnEl) {
  const orig = btnEl ? btnEl.textContent : '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = 'Gönderiliyor...';
  }
  try {
    const r = await fetch('/api/direct/backup-all', { method: 'POST' });
    const j = await r.json();
    if (!j.ok) {
      showToast(j.error || 'Toplu yedekleme başlatılamadı', true);
      if (j.error && j.error.includes('hedef')) switchNav('vault');
      return;
    }
    showToast(
      j.queuedCount > 0
        ? `${j.queuedCount} yerel kayıt kalıcı bulut kuyruğuna eklendi.`
        : 'Tüm kayıtlar zaten kalıcı buluta aktarılmış veya kuyrukta.'
    );
    ensureVaultPolling();
    loadVaultStatus(false);
  } catch (e) {
    showToast(e.message, true);
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = orig;
    }
  }
}

async function triggerDirectScanNow() {
  const r = await fetch('/api/direct/scan-now', { method: 'POST' });
  const j = await r.json();
  if (j.ok) {
    showToast('Tüm takip edilen yayıncılar canlı kontrol ediliyor...');
    ensureDirectPolling();
    setTimeout(() => loadDirectStatus(false), 1800);
  }
}

async function startDirectRecord(platform, username, btnEl) {
  if (!isActiveMember()) {
    openVipModal('Canlı Kayıt Başlatmak İçin VIP Üyelik Gerekir', 'Ön izleme modundasınız. Kişiye özel 7/24 FFmpeg canlı kayıt için paket seçin veya @esrabgaaa ile iletişime geçin.');
    return;
  }
  const orig = btnEl ? btnEl.textContent : '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = 'Başlatılıyor...';
  }
  try {
    const r = await fetch('/api/direct/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ type: platform, username }),
    });
    const j = await r.json();
    if (j.membershipRequired) {
      showMembershipRequired(j, 'Canlı Kayıt İçin VIP Üyelik Gerekir');
      return;
    }
    if (!j.ok) {
      showToast(j.error || 'Canlı kayıt başlatılamadı', true);
      return;
    }
    showToast(
      j.alreadyRecording
        ? `@${username} için FFmpeg canlı kaydı zaten aktif!`
        : `@${username} için kesin FFmpeg canlı kaydı BAŞLATILDI!`
    );
    ensureDirectPolling();
    await loadDirectStatus(false);
  } catch (e) {
    showToast(e.message, true);
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      if (btnEl.id !== 'btnHeroDirectRecord') btnEl.textContent = orig;
    }
  }
}

async function stopDirectRecord(recId, btnEl) {
  if (!isActiveMember()) { openVipModal(); return; }
  if (btnEl) btnEl.disabled = true;
  try {
    const r = await fetch('/api/direct/stop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ recordingId: recId }),
    });
    const j = await r.json();
    if (j.ok) {
      showToast('Kayıt durduruldu ve MP4 dosyası hazırlandı.');
      await loadDirectStatus(false);
    } else {
      showToast(j.error || 'Durdurulamadı', true);
    }
  } finally {
    if (btnEl) btnEl.disabled = false;
  }
}

async function deleteDirectRecord(recId, btnEl) {
  if (!isActiveMember()) { openVipModal(); return; }
  if (btnEl) btnEl.disabled = true;
  try {
    const r = await fetch('/api/direct/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ recordingId: recId }),
    });
    const j = await r.json();
    if (j.ok) {
      showToast('Kayıt silindi.');
      await loadDirectStatus(false);
    } else if (j.error) {
      showToast(j.error, true);
    }
  } finally {
    if (btnEl) btnEl.disabled = false;
  }
}

async function enqueueDirectBackup(recId, btnEl) {
  if (!isActiveMember()) {
    openVipModal('Bulut Yedekleme İçin VIP Üyelik Gerekir');
    return;
  }
  if (btnEl) btnEl.disabled = true;
  try {
    const r = await fetch('/api/direct/backup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ recordingId: recId }),
    });
    const j = await r.json();
    if (j.membershipRequired) {
      showMembershipRequired(j, 'Bulut Yedekleme İçin VIP Üyelik Gerekir');
      return;
    }
    if (!j.ok) {
      showToast(j.error || 'Yedekleme başlatılamadı', true);
      if (j.error && j.error.includes('hedef')) switchNav('vault');
      return;
    }
    showToast(`Kesin kayıt bulut kuyruğuna eklendi (${(j.destinations || []).join(', ')})`);
    ensureVaultPolling();
    loadVaultStatus(false);
  } finally {
    if (btnEl) btnEl.disabled = false;
  }
}

async function openDirectActiveModal(recId) {
  if (!isActiveMember()) {
    openVipModal('Canlı Kayıt İzlemek İçin VIP Üyelik Gerekir');
    return;
  }
  const act = (state.directStatus?.activeRecordings || []).find(x => x.recordingId === recId);
  if (!act) return;
  stopActiveInlineCard();
  stopAllMedia();
  const reqId = ++state.modalReqSeq;
  state.activeModalIdx = -1;
  state.activeModalStream = null;
  state.activeLiveModalUser = { type: act.platform || 'tiktok', username: act.username || '' };

  const waitBox = document.getElementById('modalLiveWait');
  if (waitBox) {
    waitBox.style.display = 'none';
    waitBox.innerHTML = '';
  }
  document.getElementById('modalBackdrop').classList.add('open');

  const mPlat = document.getElementById('modalPlatform');
  mPlat.textContent = (act.platform || 'tiktok').toUpperCase();
  mPlat.className = `badge ${platformClass(act.platform)}`;
  document.getElementById('modalTitle').textContent = `@${act.username}`;
  document.getElementById('modalDate').textContent = fmtDate(act.startedAt);
  document.getElementById('modalFullDownloadBtn').href = '#';

  const videoEl = document.getElementById('modalVideo');
  const plat = act.platform || 'tiktok';
  const uname = act.username || '';
  const h264Url = `/api/direct/live-stream?type=${encodeURIComponent(plat)}&username=${encodeURIComponent(uname)}&h264=1`;

  document.getElementById('modalStreamInfo').textContent =
    `CANLI KAYITTAN İZLENİYOR · ${fmtDuration(act.elapsedSec)} · ${fmtBytes(act.bytesWritten) || '0 MB'}`;
  document.getElementById('modalMetaInfo').innerHTML = `
    <span>Durum</span><strong>FFMPEG KAYDEDİYOR</strong>
    <span>Kayıt ID</span><strong>${esc(act.recordingId)}</strong>
    <span>Yazılan</span><strong>${esc(fmtBytes(act.bytesWritten) || '0 MB')}</strong>
    <span>Kalite</span><strong>${esc(act.quality)}</strong>
  `;
  document.getElementById('modalPartsList').innerHTML = `
    <div style="display:flex;flex-direction:column;gap:8px">
      <div class="live-dvr-controls">
        <button type="button" class="btn btn-primary btn-xs" id="btnLiveWatchHls">Canlı Yayın (HLS)</button>
        <button type="button" class="btn btn-xs" id="btnLiveWatchFromStart">⏮ Baştan İzle (0:00)</button>
        <button type="button" class="btn btn-xs" id="btnLiveJumpEdge">⏩ Canlı Uca Git</button>
        <button type="button" class="btn btn-emerald-soft btn-xs" id="btnLiveWatchH264">⚡ Evrensel H.264</button>
      </div>
      <button type="button" class="btn btn-danger-soft btn-sm" style="width:100%" onclick="stopDirectRecord('${jsEsc(act.recordingId)}', this); closeModal();">
        Kaydı Durdur ve MP4 Olarak Kaydet
      </button>
    </div>
  `;

  let switchedH264 = false;
  const playH264Live = () => {
    if (reqId !== state.modalReqSeq || !document.getElementById('modalBackdrop').classList.contains('open')) return;
    switchedH264 = true;
    destroyVideoPlayer(videoEl);
    prepareVideoForPlay(videoEl);
    videoEl.onerror = null;
    videoEl.src = h264Url;
    playVideoSafe(videoEl);
    const infoEl = document.getElementById('modalStreamInfo');
    if (infoEl) {
      infoEl.textContent = `GERÇEK ZAMANLI CANLI (Evrensel H.264) · @${uname} · Kayıt arkada devam ediyor`;
    }
  };

  const playHlsLive = (startPos = -1) => {
    if (reqId !== state.modalReqSeq || !document.getElementById('modalBackdrop').classList.contains('open')) return;
    switchedH264 = false;
    attachCustomHlsUrl(
      videoEl,
      act.hlsUrl,
      () => {
        if (reqId !== state.modalReqSeq) return;
        const modeLabel = startPos === 0 ? 'BAŞTAN İZLENİYOR (0:00 → CANLI)' : 'CANLI KAYITTAN İZLENİYOR (HLS)';
        const infoEl = document.getElementById('modalStreamInfo');
        if (infoEl) {
          infoEl.textContent = `${modeLabel} · ${fmtDuration(act.elapsedSec)} · ${fmtBytes(act.bytesWritten) || '0 MB'}`;
        }
      },
      () => {
        if (!switchedH264) playH264Live();
      },
      true,
      startPos
    );
    videoEl.onerror = () => {
      if (reqId !== state.modalReqSeq || switchedH264) return;
      playH264Live();
    };
  };

  const btnHls = document.getElementById('btnLiveWatchHls');
  const btnFromStart = document.getElementById('btnLiveWatchFromStart');
  const btnJumpEdge = document.getElementById('btnLiveJumpEdge');
  const btnH264 = document.getElementById('btnLiveWatchH264');
  if (btnHls) btnHls.onclick = () => playHlsLive(-1);
  if (btnFromStart) btnFromStart.onclick = () => playHlsLive(0);
  if (btnJumpEdge) {
    btnJumpEdge.onclick = () => {
      if (videoEl._hls) {
        let edge = videoEl._hls.liveSyncPosition;
        if (edge == null || Number.isNaN(edge)) {
          if (videoEl.seekable && videoEl.seekable.length) {
            edge = Math.max(0, videoEl.seekable.end(videoEl.seekable.length - 1) - 2);
          }
        }
        if (edge != null && !Number.isNaN(edge)) {
          videoEl.currentTime = edge;
          playVideoSafe(videoEl);
          return;
        }
      }
      playHlsLive(-1);
    };
  }
  if (btnH264) btnH264.onclick = playH264Live;

  if ((act.segmentsCount || 0) >= 1) {
    playHlsLive(-1);
  } else {
    playH264Live();
  }
}

function openDirectFinishedModal(recId) {
  if (!isActiveMember()) {
    openVipModal('Kaydı İzlemek İçin VIP Üyelik Gerekir');
    return;
  }
  const fin = (state.directStatus?.finishedRecordings || []).find(x => x.recordingId === recId);
  if (!fin) return;
  const hasCloud = Boolean(fin.hasCloudStream || state.ledgerMap[fin.documentId]?.telegram?.ok);
  if (fin.hasLocalFile === false && !hasCloud) {
    const driveUrl = (state.ledgerMap[fin.documentId]?.gdrive?.webViewLink) || '';
    if (driveUrl) {
      window.open(driveUrl, '_blank', 'noopener');
    } else {
      showToast('Bu kayıt diskten temizlenip Telegram/Google Drive bulut arşivine aktarıldı.');
    }
    return;
  }
  const fakeItem = {
    id: fin.recordingId,
    documentId: fin.documentId || `direct_${fin.recordingId}`,
    source: 'direct',
    cloudStream: fin.hasLocalFile === false && hasCloud,
    directId: fin.recordingId,
    directVideoUrl: fin.videoUrl,
    fullDownloadUrl: fin.downloadUrl,
    createdAt: fin.createdAt,
    totalDuration: fin.duration || 0,
    totalSizeBytes: fin.sizeBytes || 0,
    previewUrl: fin.thumbUrl || fin.avatarUrl || '',
    posterUrl: fin.thumbUrl || fin.avatarUrl || '',
    width: fin.width || 0,
    height: fin.height || 0,
    partsCount: 1,
    follower: { username: fin.username, type: fin.platform, avatarUrl: fin.avatarUrl || '' },
  };
  let idx = state.items.findIndex(x => x && x.documentId === fakeItem.documentId);
  if (idx < 0) {
    idx = state.items.length;
    state.items.push(fakeItem);
  } else {
    state.items[idx] = fakeItem;
  }
  openModal(idx);
}

// ----------------------------------------------------------------------
// Permanent Cloud Vault (Telegram / Google Drive / S3-R2)
// ----------------------------------------------------------------------
function renderModalVaultSection(it) {
  const el = document.getElementById('modalVaultSection');
  if (!el || !it) return;
  const dests = state.ledgerMap[it.documentId] || {};
  const links = [];
  if (dests.telegram && dests.telegram.ok) {
    links.push(`<span class="badge badge-emerald">Telegram (${dests.telegram.parts || 1} Parça)</span>`);
  }
  if (dests.gdrive && dests.gdrive.ok) {
    links.push(`<a href="${esc(dests.gdrive.webViewLink)}" target="_blank" rel="noopener" class="btn btn-xs btn-emerald-soft">Google Drive'da Aç</a>`);
  }
  if (dests.s3 && dests.s3.ok) {
    if (dests.s3.url) {
      links.push(`<a href="${esc(dests.s3.url)}" target="_blank" rel="noopener" class="btn btn-xs btn-emerald-soft">S3/R2 Aç</a>`);
    } else {
      links.push(`<span class="badge badge-emerald">S3/R2 Yedekli</span>`);
    }
  }
  const idx = state.activeModalIdx;
  el.innerHTML = `
    <div class="side-section-title">Kalıcı Bulut Kopyaları</div>
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">${links.length ? links.join('') : '<span style="font-size:12px;color:var(--muted)">Henüz kalıcı buluta aktarılmadı.</span>'}</div>
    <button type="button" class="btn btn-sm" style="width:100%" onclick="enqueueCardBackup(${idx}, this)">Şimdi Kalıcı Buluta Yedekle</button>
  `;
}

async function enqueueCardBackup(idx, btnEl) {
  if (!isActiveMember()) {
    openVipModal('Buluta Yedekleme İçin VIP Üyelik Gerekir');
    return;
  }
  const it = state.items[idx];
  if (!it) return;
  if (btnEl) btnEl.disabled = true;
  try {
    const r = await fetch('/api/backup/enqueue', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ recording: it }),
    });
    const j = await r.json();
    if (j.membershipRequired) {
      showMembershipRequired(j, 'Bulut Yedekleme İçin VIP Üyelik Gerekir');
      return;
    }
    if (!j.ok) {
      showToast(j.error || 'Yedekleme başlatılamadı', true);
      if (j.error && j.error.includes('hedef')) switchNav('vault');
      return;
    }
    if (j.queued) {
      showToast(`Yedekleme kuyruğa alındı (${(j.destinations || []).join(', ')})`);
      ensureVaultPolling();
      loadVaultStatus(false);
    } else if (j.reason === 'already_backed_up') {
      showToast('Bu video zaten tüm aktif hedeflere yedekli.');
    } else {
      showToast('Bu video zaten kuyrukta veya yükleniyor.');
    }
  } catch (e) {
    showToast(e.message, true);
  } finally {
    if (btnEl) btnEl.disabled = false;
  }
}

async function backfillCurrentCreator() {
  if (!isActiveMember()) {
    openVipModal('Toplu Yedekleme İçin VIP Üyelik Gerekir');
    return;
  }
  const p = state.currentProfile;
  if (!p || !p.username) return;
  const btn = document.getElementById('btnHeroBackfill');
  if (btn) btn.disabled = true;
  try {
    const r = await fetch('/api/backup/backfill', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: p.username, type: p.type, maxPages: 18 }),
    });
    const j = await r.json();
    if (j.membershipRequired) {
      showMembershipRequired(j, 'Toplu Yedekleme İçin VIP Üyelik Gerekir');
      return;
    }
    if (!j.ok) {
      showToast(j.error || 'Toplu yedekleme hatası', true);
      if (j.error && j.error.includes('hedef')) switchNav('vault');
      return;
    }
    showToast(`@${p.username}: ${j.queuedCount} eksik video yedekleme kuyruğuna eklendi.`);
    ensureVaultPolling();
    loadVaultStatus(false);
  } catch (e) {
    showToast(e.message, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function hydrateVaultForm(cfg) {
  if (!cfg) return;
  document.getElementById('vaultEnabledChk').checked = Boolean(cfg.enabled);
  document.getElementById('vaultIntervalSel').value = String(cfg.scan_interval_minutes || 5);
  document.getElementById('vaultAutoBackfillChk').checked = Boolean(cfg.auto_backfill_existing);

  const tg = cfg.telegram || {};
  document.getElementById('tgEnabled').checked = Boolean(tg.enabled);
  document.getElementById('tgBotToken').value = tg.bot_token || '';
  document.getElementById('tgChatId').value = tg.chat_id || '';
  document.getElementById('tgApiId').value = tg.api_id || '';
  document.getElementById('tgApiHash').value = tg.api_hash || '';
  document.getElementById('tgNotify').checked = tg.send_notifications !== false;

  const gd = cfg.gdrive || {};
  document.getElementById('gdEnabled').checked = Boolean(gd.enabled);
  document.getElementById('gdClientId').value = gd.client_id || '';
  document.getElementById('gdClientSecret').value = gd.client_secret || '';
  document.getElementById('gdFolderId').value = gd.folder_id || '';
  document.getElementById('gdRefreshToken').value = gd.refresh_token || '';
  document.getElementById('gdRedirectUri').value = `${window.location.origin}/api/backup/gdrive/callback`;

  const s3 = cfg.s3 || {};
  document.getElementById('s3Enabled').checked = Boolean(s3.enabled);
  document.getElementById('s3Endpoint').value = s3.endpoint_url || '';
  document.getElementById('s3Bucket').value = s3.bucket || '';
  document.getElementById('s3Region').value = s3.region || 'auto';
  document.getElementById('s3AccessKey').value = s3.access_key || '';
  document.getElementById('s3SecretKey').value = s3.secret_key || '';
  document.getElementById('s3PublicUrl').value = s3.public_base_url || '';
  state.vaultFormHydrated = true;
}

async function loadVaultStatus(forceHydrate = false) {
  try {
    const r = await apiFetch('/api/backup/status');
    if (!r.ok) return;
    const j = await r.json();
    if (!j.ok) return;

    state.vaultStatus = j;
    state.ledgerMap = j.ledgerSummary || {};

    const isAdm = !j.restricted && state.currentUser?.role === 'admin';
    const cfgWrap = document.getElementById('vaultAdminConfigWrap');
    if (cfgWrap) cfgWrap.style.display = isAdm ? 'block' : 'none';

    const vCount = document.getElementById('navVaultCount');
    if (vCount) vCount.textContent = j.ledgerCount || 0;
    const kpiArch = document.getElementById('vaultKpiArchived');
    if (kpiArch) kpiArch.textContent = j.ledgerCount || 0;

    const totalQ = (j.activeJob ? 1 : 0) + (j.queue ? j.queue.length : 0);
    const kpiQ = document.getElementById('vaultKpiQueue');
    if (kpiQ) kpiQ.textContent = totalQ;

    const liveDot = document.getElementById('navVaultLiveDot');
    if (liveDot) liveDot.style.display = totalQ > 0 ? 'inline-block' : 'none';

    const scanTxt = document.getElementById('vaultLastScanTxt');
    if (scanTxt) {
      scanTxt.textContent = j.lastScanAt ? `Son tarama: ${fmtDate(j.lastScanAt)}` : 'Otomatik tarama hazır';
    }

    const destWrap = document.getElementById('vaultKpiDests');
    if (destWrap) {
      const ds = j.enabledDestinations || [];
      const labels = { telegram: 'Telegram', gdrive: 'Google Drive', s3: 'S3 / R2' };
      destWrap.innerHTML = ds.length
        ? ds.map(d => `<span class="badge badge-emerald">${labels[d] || d}</span>`).join('')
        : '<span class="badge">Henüz Aktif Hedef Yok</span>';
    }

    if (isAdm && (forceHydrate || !state.vaultFormHydrated)) {
      hydrateVaultForm(j.config);
    }

    if (state.mode === 'vault') {
      renderVaultTransferState(j);
      renderVaultLogs(j.logs || []);
    }

    state.items.forEach((it, idx) => {
      if (!it || !isDocBackedUp(it.documentId)) return;
      const tl = document.getElementById(`badge-tl-${idx}`);
      if (tl && !tl.querySelector('.badge-yedekli')) {
        const sp = document.createElement('span');
        sp.className = 'badge badge-emerald badge-yedekli';
        sp.textContent = 'Yedekli';
        tl.appendChild(sp);
      }
    });
    if (state.activeModalIdx >= 0 && document.getElementById('modalBackdrop').classList.contains('open')) {
      renderModalVaultSection(state.items[state.activeModalIdx]);
    }

    if (totalQ > 0 || state.mode === 'vault') {
      ensureVaultPolling();
    } else if (state.vaultPollTimer) {
      clearInterval(state.vaultPollTimer);
      state.vaultPollTimer = null;
    }
  } catch (e) {}
}

function renderVaultTransferState(j) {
  const activeEl = document.getElementById('vaultActiveCard');
  const queueEl = document.getElementById('vaultQueueList');
  const sumEl = document.getElementById('vaultQueueSummary');
  if (!activeEl || !queueEl) return;

  const q = j.queue || [];
  const act = j.activeJob;
  if (sumEl) {
    sumEl.textContent = act ? `Aktif Aktarım · Bekleyen: ${q.length}` : `Bekleyen: ${q.length}`;
  }

  if (act) {
    activeEl.innerHTML = `
      <div style="background:var(--bg-elev);border:1px solid var(--border-strong);border-radius:12px;padding:12px 14px">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px;flex-wrap:wrap">
          <div>
            <strong>@${esc(act.username)}</strong> <span class="badge ${platformClass(act.platform)}">${esc(act.platform)}</span>
            <span class="mono" style="font-size:11.5px;color:var(--muted);margin-left:6px">${esc(act.documentId)}</span>
          </div>
          <div style="display:flex;align-items:center;gap:8px">
            <span class="mono" style="font-weight:700;color:var(--accent-text)">${act.percent || 0}%</span>
            <button type="button" class="btn btn-danger-soft btn-xs" onclick="cancelVaultJob('${esc(act.jobId)}')">İptal</button>
          </div>
        </div>
        <div class="progress-track" style="margin-bottom:6px"><div class="progress-fill" style="width:${act.percent || 0}%"></div></div>
        <div style="font-size:12px;color:var(--muted)">${esc(act.detail || act.stage)}</div>
      </div>
    `;
  } else {
    activeEl.innerHTML = '<span style="font-size:13px;color:var(--muted)">Şu anda aktif bir yedekleme aktarımı yok.</span>';
  }

  queueEl.innerHTML = q.slice(0, 8).map(item => `
    <div style="display:flex;align-items:center;justify-content:space-between;padding:7px 10px;background:var(--bg-elev);border:1px solid var(--border);border-radius:8px;font-size:12px">
      <span><strong>@${esc(item.username)}</strong> (${esc(item.platform)}) · <span class="mono">${esc(item.documentId)}</span> -> ${(item.destinations || []).join(', ')}</span>
      <button type="button" class="btn btn-xs" onclick="cancelVaultJob('${esc(item.jobId)}')">Çıkar</button>
    </div>
  `).join('');
}

function renderVaultLogs(logs) {
  const el = document.getElementById('vaultLogs');
  if (!el) return;
  const sig = !logs.length
    ? 'empty'
    : `${logs.length}|${logs[0]?.ts || ''}|${logs[logs.length - 1]?.ts || ''}|${logs[logs.length - 1]?.msg || ''}`;
  if (state._sigs.vaultLogs === sig) return;
  state._sigs.vaultLogs = sig;
  if (!logs.length) {
    el.textContent = 'Henüz sistem günlüğü yok.';
    return;
  }
  el.innerHTML = logs.map(l => `
    <div class="vault-log-line ${esc(l.level)}">[${esc((l.ts || '').slice(11, 19))}] ${esc(l.msg)}</div>
  `).join('');
}

async function loadVaultLedger() {
  try {
    const r = await apiFetch('/api/backup/ledger');
    if (!r.ok) return;
    const j = await r.json();
    if (j.ok) {
      state.ledgerItems = j.items || [];
      renderVaultLedger();
    }
  } catch (e) {}
}

function renderVaultLedger() {
  const body = document.getElementById('vaultLedgerBody');
  if (!body) return;
  const q = (document.getElementById('vaultLedgerFilter')?.value || '').trim().toLowerCase();
  const filtered = state.ledgerItems.filter(it => {
    if (!q) return true;
    return (it.username || '').toLowerCase().includes(q) || (it.documentId || '').toLowerCase().includes(q) || (it.platform || '').toLowerCase().includes(q);
  });

  const sig = `${q}|${filtered.length}|` + filtered.map(it => {
    const ds = it.destinations || {};
    return `${it.documentId}:${it.updatedAt || ''}:${ds.telegram?.ok ? 1 : (ds.telegram ? 0 : '')}:${ds.gdrive?.ok ? 1 : (ds.gdrive ? 0 : '')}:${ds.s3?.ok ? 1 : (ds.s3 ? 0 : '')}`;
  }).join('|');
  if (state._sigs.vaultLedger === sig) return;
  state._sigs.vaultLedger = sig;

  if (!filtered.length) {
    body.innerHTML = '<tr><td colspan="5" style="color:var(--muted);text-align:center;padding:20px">Eşleşen yedek kaydı bulunamadı.</td></tr>';
    return;
  }

  body.innerHTML = filtered.map(it => {
    const ds = it.destinations || {};
    const chips = [];
    if (ds.telegram) {
      chips.push(ds.telegram.ok
        ? `<span class="badge badge-emerald">TG (${ds.telegram.parts || 1}P)</span>`
        : `<span class="badge badge-live" title="${esc(ds.telegram.error)}">TG Hata</span>`);
    }
    if (ds.gdrive) {
      chips.push(ds.gdrive.ok
        ? `<a href="${esc(ds.gdrive.webViewLink)}" target="_blank" rel="noopener" class="badge badge-emerald">Drive Aç</a>`
        : `<span class="badge badge-live" title="${esc(ds.gdrive.error)}">Drive Hata</span>`);
    }
    if (ds.s3) {
      chips.push(ds.s3.ok
        ? (ds.s3.url ? `<a href="${esc(ds.s3.url)}" target="_blank" rel="noopener" class="badge badge-emerald">S3/R2 Aç</a>` : `<span class="badge badge-emerald">S3/R2</span>`)
        : `<span class="badge badge-live" title="${esc(ds.s3.error)}">S3 Hata</span>`);
    }
    return `
      <tr>
        <td><strong>@${esc(it.username)}</strong> <span class="badge ${platformClass(it.platform)}">${esc(it.platform)}</span></td>
        <td class="mono">${fmtDate(it.createdAt || it.updatedAt)}</td>
        <td class="mono">${fmtDuration(it.duration)} · ${fmtBytes(it.sizeBytes) || '-'}</td>
        <td><div style="display:flex;gap:5px;flex-wrap:wrap">${chips.join('')}</div></td>
        <td>
          <div style="display:flex;gap:6px">
            <button type="button" class="btn btn-xs" onclick="quickProfile('${esc(it.platform)}','${esc(it.username)}')">Profil</button>
            <button type="button" class="btn btn-danger-soft btn-xs" onclick="removeLedgerEntry('${esc(it.documentId)}')">Sil</button>
          </div>
        </td>
      </tr>
    `;
  }).join('');
}

async function saveVaultEngineSettings() {
  const payload = {
    enabled: document.getElementById('vaultEnabledChk').checked,
    scan_interval_minutes: Number(document.getElementById('vaultIntervalSel').value || 5),
    auto_backfill_existing: document.getElementById('vaultAutoBackfillChk').checked,
  };
  const r = await fetch('/api/backup/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const j = await r.json();
  if (j.ok) {
    showToast(payload.enabled ? '7/24 Oto-Yedek motoru aktif edildi.' : 'Oto-Yedek motoru duraklatıldı.');
    loadVaultStatus(false);
  }
}

async function saveDestinationConfig(dest) {
  const payload = {};
  if (dest === 'telegram') {
    payload.telegram = {
      enabled: document.getElementById('tgEnabled').checked,
      bot_token: document.getElementById('tgBotToken').value,
      chat_id: document.getElementById('tgChatId').value,
      api_id: document.getElementById('tgApiId').value,
      api_hash: document.getElementById('tgApiHash').value,
      send_notifications: document.getElementById('tgNotify').checked,
    };
  } else if (dest === 'gdrive') {
    payload.gdrive = {
      enabled: document.getElementById('gdEnabled').checked,
      client_id: document.getElementById('gdClientId').value,
      client_secret: document.getElementById('gdClientSecret').value,
      folder_id: document.getElementById('gdFolderId').value,
      refresh_token: document.getElementById('gdRefreshToken').value,
    };
  } else if (dest === 's3') {
    payload.s3 = {
      enabled: document.getElementById('s3Enabled').checked,
      endpoint_url: document.getElementById('s3Endpoint').value,
      bucket: document.getElementById('s3Bucket').value,
      region: document.getElementById('s3Region').value,
      access_key: document.getElementById('s3AccessKey').value,
      secret_key: document.getElementById('s3SecretKey').value,
      public_base_url: document.getElementById('s3PublicUrl').value,
    };
  }
  const r = await fetch('/api/backup/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const j = await r.json();
  if (j.ok) {
    showToast(`${dest.toUpperCase()} ayarları kaydedildi.`);
    loadVaultStatus(true);
  } else {
    showToast(j.error || 'Ayarlar kaydedilemedi', true);
  }
}

function selectDetectedTgChat(chatId) {
  const inp = document.getElementById('tgChatId');
  if (inp) inp.value = chatId;
  saveDestinationConfig('telegram');
}

function renderDetectedTelegramChats(chats, botStartUrl = '') {
  const wrap = document.getElementById('tgDetectedChats');
  if (!wrap) return;
  if (!chats || !chats.length) {
    wrap.innerHTML = botStartUrl
      ? `<span style="font-size:12px;color:var(--muted)">Henüz sohbet algılanmadı. Önce <a href="${esc(botStartUrl)}" target="_blank" rel="noopener" style="color:var(--accent-text);font-weight:700">Telegram botuna /start yazın</a> veya kanalınıza Yönetici olarak ekleyip "Chat ID Otomatik Bul"a tıklayın.</span>`
      : '';
    return;
  }
  wrap.innerHTML = chats.map(c => `
    <button type="button" class="btn btn-emerald-soft btn-xs" onclick="selectDetectedTgChat('${jsEsc(c.id)}')">
      ${esc(c.title || c.id)} (${esc(c.id)})
    </button>
  `).join('');
}

async function detectTelegramChats(btnEl) {
  const tok = document.getElementById('tgBotToken')?.value || '';
  const orig = btnEl ? btnEl.textContent : '';
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = 'Aranıyor...';
  }
  try {
    const r = await fetch('/api/backup/telegram/detect-chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bot_token: tok }),
    });
    const j = await r.json();
    if (!j.ok) {
      showToast(j.error || 'Chat ID bulunamadı', true);
      return;
    }
    const chats = j.chats || [];
    renderDetectedTelegramChats(chats, j.botStartUrl || '');
    if (chats.length === 1) {
      selectDetectedTgChat(chats[0].id);
      showToast(`Chat ID otomatik seçildi ve kaydedildi: ${chats[0].title} (${chats[0].id})`);
    } else if (chats.length > 1) {
      showToast(`${chats.length} sohbet bulundu — seçmek istediğinizin üzerine tıklayın.`);
    } else {
      showToast(`${j.bot} için sohbet görülmedi — önce bota /start yazın veya kanalınıza ekleyin.`, true);
    }
  } catch (e) {
    showToast(e.message, true);
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = orig;
    }
  }
}

async function testDestination(dest, btnEl) {
  await saveDestinationConfig(dest);
  const orig = btnEl.textContent;
  btnEl.disabled = true;
  btnEl.textContent = 'Test...';
  try {
    const r = await fetch(`/api/backup/test/${dest}`, { method: 'POST' });
    const j = await r.json();
    if (j.ok) {
      if (dest === 'telegram' && j.resolvedChatId) {
        const inp = document.getElementById('tgChatId');
        if (inp) inp.value = j.resolvedChatId;
      }
      const info = dest === 'telegram' ? `${j.bot} · ${j.mode}` : dest === 'gdrive' ? `${j.email} (${j.used} / ${j.limit})` : `Bucket: ${j.bucket}`;
      showToast(`Bağlantı başarılı: ${info}`);
    } else {
      if (dest === 'telegram' && (j.detectedChats || j.botStartUrl)) {
        renderDetectedTelegramChats(j.detectedChats || [], j.botStartUrl || '');
      }
      showToast(j.error || 'Test başarısız', true);
    }
  } catch (e) {
    showToast(e.message, true);
  } finally {
    btnEl.disabled = false;
    btnEl.textContent = orig;
  }
}

async function copyGdRedirectUri() {
  const val = document.getElementById('gdRedirectUri')?.value || '';
  if (!val) return;
  try {
    await navigator.clipboard.writeText(val);
    showToast(`Redirect URI kopyalandı: ${val}`);
  } catch (e) {
    const inp = document.getElementById('gdRedirectUri');
    if (inp) { inp.select(); }
    showToast('Adres seçildi — Ctrl+C ile kopyalayıp Google Console\'a yapıştırın.');
  }
}

async function exchangeManualGdCode(btnEl) {
  await saveDestinationConfig('gdrive');
  const codeOrUrl = document.getElementById('gdManualCodeInput')?.value?.trim() || '';
  if (!codeOrUrl) {
    showToast('Lütfen Google yönlendirme URL\'sini veya yetki kodunu yapıştırın.', true);
    return;
  }
  const orig = btnEl ? btnEl.textContent : '';
  if (btnEl) { btnEl.disabled = true; btnEl.textContent = 'Bağlanıyor...'; }
  try {
    const r = await fetch('/api/backup/gdrive/exchange-code', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code_or_url: codeOrUrl }),
    });
    const j = await r.json();
    if (!j.ok) {
      showToast(j.error || 'Google Drive kodu onaylanamadı', true);
      return;
    }
    const inp = document.getElementById('gdManualCodeInput');
    if (inp) inp.value = '';
    showToast('Google Drive başarıyla bağlandı! Yedekleme otomatik başlatıldı.');
    await loadVaultStatus(true);
  } catch (e) {
    showToast(e.message, true);
  } finally {
    if (btnEl) { btnEl.disabled = false; btnEl.textContent = orig; }
  }
}

async function connectGoogleDriveOAuth() {
  await saveDestinationConfig('gdrive');
  const r = await fetch('/api/backup/gdrive/auth-url');
  const j = await r.json();
  if (!j.ok) {
    showToast(j.error || 'OAuth linki oluşturulamadı', true);
    return;
  }
  window.location.href = j.authUrl;
}

async function triggerVaultScanNow() {
  const r = await fetch('/api/backup/scan-now', { method: 'POST' });
  const j = await r.json();
  if (j.ok) {
    showToast('Tüm takip edilen yayıncılar taranıyor...');
    ensureVaultPolling();
    setTimeout(() => loadVaultStatus(false), 1200);
  } else {
    showToast(j.error || 'Tarama başlatılamadı', true);
  }
}

async function cancelVaultJob(jobId) {
  await fetch('/api/backup/cancel', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ jobId }),
  });
  loadVaultStatus(false);
}

async function removeLedgerEntry(docId) {
  await apiFetch('/api/backup/ledger/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ documentId: docId }),
  });
  state._sigs.vaultLedger = '';
  await loadVaultStatus(false);
  await loadVaultLedger();
  showToast('Kayıt arşiv listesinden kaldırıldı (tekrar yedeklenebilir).');
}

async function cleanupVaultErrors() {
  try {
    const r = await apiFetch('/api/backup/ledger/cleanup-errors', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const j = await r.json();
    if (!r.ok || !j.ok) {
      showToast(j.error || 'Hatalı satırlar temizlenemedi.', true);
      return;
    }
    state._sigs.vaultLedger = '';
    await loadVaultStatus(false);
    await loadVaultLedger();
    showToast(
      j.removed > 0
        ? `${j.removed} adet hatalı/boş yedekleme satırı temizlendi.`
        : 'Temizlenecek hatalı satır bulunamadı.'
    );
  } catch (e) {
    showToast(e.message, true);
  }
}

function ensureVaultPolling() {
  if (state.vaultPollTimer) return;
  state.vaultPollTimer = setInterval(() => {
    if (document.hidden) return;
    loadVaultStatus(false);
    if (state.mode === 'vault') loadVaultLedger();
  }, 4000);
}

// ----------------------------------------------------------------------
// AI Moments & Dialogue Search (/my/moments)
// ----------------------------------------------------------------------
function getMomentsState() {
  if (!state.moments) {
    state.moments = {
      query: '',
      kind: 'visual',
      platform: '',
      sort: 'relevance',
      sens: 'normal',
      minDur: 0,
      page: 1,
      pageSize: 12,
      total: 0,
      hasMore: false,
      loading: false,
      items: [],
      searchableCount: 0,
    };
  }
  return state.moments;
}

async function loadMomentsCount(forceFresh = false) {
  try {
    const r = await fetch(`/api/moments/count${forceFresh ? '?fresh=1' : ''}`);
    const j = await r.json();
    if (!j.ok || !j.count) return;
    const ms = getMomentsState();
    ms.searchableCount = Number(j.count) || 0;
    const badge = document.getElementById('momentsCountBadge');
    if (badge) badge.textContent = `${ms.searchableCount.toLocaleString('tr-TR')} video dizinlendi`;
    const navCnt = document.getElementById('navMomentsCount');
    if (navCnt) {
      navCnt.textContent = ms.searchableCount >= 1000
        ? `${(ms.searchableCount / 1000).toFixed(1)}K`
        : String(ms.searchableCount);
    }
  } catch (e) {}
}

function quickMomentSearch(q) {
  const inp = document.getElementById('momentsQuery');
  if (inp) inp.value = q;
  searchMoments(false);
}

function onMomentsFilterChange() {
  const inp = document.getElementById('momentsQuery');
  if (inp && inp.value.trim()) {
    searchMoments(false);
  } else {
    loadMomentsFeed(false);
  }
}

async function loadMomentsFeed(append = false) {
  const ms = getMomentsState();
  const grid = document.getElementById('momentsGrid');
  const skel = document.getElementById('momentsSkeleton');
  const btnMore = document.getElementById('btnMomentsLoadMore');
  const sumEl = document.getElementById('momentsSummaryText');
  const gateBadge = document.getElementById('momentsGateBadge');
  const gateBanner = document.getElementById('momentsGateBanner');
  const platform = document.getElementById('momentsPlatform')?.value || '';
  const targetPage = append ? (ms.page + 1) : 1;

  ms.loading = true;
  ms.isFeed = true;
  if (!append) {
    ms.items = [];
    ms.page = 1;
    if (grid) grid.innerHTML = '';
    if (skel) skel.style.display = 'grid';
  }
  if (btnMore) btnMore.style.display = 'none';
  if (gateBanner) gateBanner.style.display = 'none';

  try {
    const r = await fetch(`/api/moments/feed?type=${encodeURIComponent(platform)}&page=${targetPage}&pageSize=${ms.pageSize}`);
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || 'Anlar akışı yüklenemedi');

    ms.query = '';
    ms.platform = platform;
    ms.page = j.page || targetPage;
    ms.total = Number(j.total || 0);
    ms.hasMore = Boolean(j.hasMore);

    const existingIds = new Set(append ? ms.items.map(x => x.documentId) : []);
    const incoming = (j.items || []).filter(x => x && x.documentId && !existingIds.has(x.documentId));
    const offset = ms.items.length;
    ms.items = append ? ms.items.concat(incoming) : incoming;
    state.items = [...ms.items];

    if (gateBadge) {
      gateBadge.style.display = 'inline-flex';
      gateBadge.textContent = 'Önbellek + Sınırsız Akış';
    }

    renderMomentCards(incoming, offset, append);
    if (btnMore) btnMore.style.display = ms.hasMore ? 'inline-flex' : 'none';
    if (sumEl) {
      const cq = (j.cachedQueries || []).length ? ` · Hazır etiketler: ${j.cachedQueries.slice(0, 3).join(', ')}` : '';
      sumEl.textContent = `Anlar Akışı · ${ms.items.length} yayın listeleniyor${cq}`;
    }
  } catch (e) {
    if (sumEl) sumEl.textContent = `Hata: ${e.message}`;
  } finally {
    ms.loading = false;
    if (skel) skel.style.display = 'none';
  }
}

function searchMomentsArchiveOnly() {
  return searchMoments(false, 'archive');
}

async function searchMoments(append = false, modeOverride = 'auto') {
  const ms = getMomentsState();
  const inp = document.getElementById('momentsQuery');
  const q = (inp ? inp.value : ms.query).trim();
  const grid = document.getElementById('momentsGrid');
  const skel = document.getElementById('momentsSkeleton');
  const btnMore = document.getElementById('btnMomentsLoadMore');
  const sumEl = document.getElementById('momentsSummaryText');
  const gateBadge = document.getElementById('momentsGateBadge');
  const gateBanner = document.getElementById('momentsGateBanner');

  if (!q) {
    return loadMomentsFeed(false);
  }
  if (!isActiveMember()) {
    openVipModal('Anlar ve Sahne Araması İçin VIP Üyelik Gerekir', 'Ön izleme modundasınız. Sahne ve söz aramalarını açmak için paket seçin veya @esrabgaaa ile iletişime geçin.');
    return;
  }

  const kind = document.getElementById('momentsKind')?.value || 'visual';
  const platform = document.getElementById('momentsPlatform')?.value || '';
  const sort = document.getElementById('momentsSort')?.value || 'relevance';
  const sens = document.getElementById('momentsSens')?.value || 'normal';
  const minDur = Number(document.getElementById('momentsMinDur')?.value || 0);
  const targetPage = append ? (ms.page + 1) : 1;
  const mode = append ? (ms.mode || modeOverride || 'auto') : (modeOverride || 'auto');

  ms.loading = true;
  ms.isFeed = false;
  if (!append) {
    ms.items = [];
    ms.page = 1;
    ms.mode = mode;
    if (grid) grid.innerHTML = '';
    if (skel) skel.style.display = 'grid';
  }
  if (btnMore) btnMore.style.display = 'none';
  if (gateBanner) gateBanner.style.display = 'none';

  const url = `/api/moments?q=${encodeURIComponent(q)}&kind=${encodeURIComponent(kind)}&type=${encodeURIComponent(platform)}&sort=${encodeURIComponent(sort)}&sens=${encodeURIComponent(sens)}&minDur=${minDur}&page=${targetPage}&pageSize=${ms.pageSize}&mode=${encodeURIComponent(mode)}`;
  try {
    const r = await apiFetch(url);
    const j = await r.json();
    if (j.membershipRequired) {
      showMembershipRequired(j, 'Anlar Araması İçin VIP Üyelik Gerekir');
      return;
    }
    if (!j.ok) throw new Error(j.error || 'Sahne araması başarısız oldu');

    ms.query = q;
    ms.kind = kind;
    ms.platform = platform;
    ms.sort = sort;
    ms.sens = sens;
    ms.minDur = minDur;
    ms.page = j.page || targetPage;
    ms.total = Number(j.total || 0);
    ms.hasMore = Boolean(j.hasMore);

    const incoming = j.items || [];
    const offset = ms.items.length;
    ms.items = append ? ms.items.concat(incoming) : incoming;
    state.items = [...ms.items];

    const gate = j.gate || {};
    if (gateBadge) {
      gateBadge.style.display = 'inline-flex';
      if (j.fallbackUnlimited || mode === 'archive') {
        gateBadge.textContent = 'Arşiv Eşleşme Modu';
      } else {
        gateBadge.textContent = gate.premium
          ? 'Premium · Sınırsız'
          : `Yapay Zeka Sahne Kotası: ${gate.remaining ?? 0}/${gate.limit ?? 3}`;
      }
    }

    if (gate.blocked && !incoming.length && !append) {
      const origUrl = j.originalMomentsUrl || `https://my.livestreamrecorder.com/my/moments?q=${encodeURIComponent(q)}`;
      const isAdmin = state.currentUser?.role === 'admin';
      if (gateBanner) {
        gateBanner.style.display = 'block';
        gateBanner.innerHTML = `<strong>Yapay Zeka Sahne Kotası Doldu (${esc(gate.limit || 3)} ücretsiz arama):</strong> <code>my.livestreamrecorder.com</code> ücretsiz hesap başına ${esc(gate.limit || 3)} yapay zeka aramasına izin verir. Alakasız sonuç göstermemek için otomatik arşiv ikamesi yapılmadı.`;
      }
      if (grid) {
        grid.innerHTML = `
          <div class="empty-state">
            <div style="font-size:15px;font-weight:700;color:var(--text);margin-bottom:6px">Yapay Zeka Sahne Kotası Doldu</div>
            <div style="margin-bottom:14px">"<strong>${esc(q)}</strong>" araması için yapay zeka kotası sınırına ulaşıldı. Orijinal siteden devam edebilir veya doğrudan arşiv araması yapabilirsiniz.</div>
            <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap">
              <a href="${esc(origUrl)}" target="_blank" rel="noopener" class="btn btn-primary btn-sm">Orijinal Moments Sayfasında Aç</a>
              <button type="button" class="btn btn-sm" onclick="searchMomentsArchiveOnly()">Arşivde Yayıncı/Etiket Ara</button>
              ${isAdmin ? '<a href="/admin" class="btn btn-emerald-soft btn-sm">Admin: Kendi LSR Hesabını Bağla</a>' : ''}
            </div>
          </div>`;
      }
      if (sumEl) {
        sumEl.textContent = `"${q}" için yapay zeka sahne kotası doldu`;
      }
      return;
    }

    if (gate.blocked && gateBanner) {
      gateBanner.style.display = 'block';
      gateBanner.innerHTML = `<strong>Arama Limiti:</strong> Önbelleğe alınmış aramalar ve arşiv yayıncı/etiket araması kullanılabilir.`;
    }

    renderMomentCards(incoming, offset, append);
    if (btnMore) btnMore.style.display = ms.hasMore ? 'inline-flex' : 'none';
    if (sumEl) {
      const trNote = (j.translatedQuery && j.translatedQuery.toLowerCase() !== q.toLowerCase()) ? ` (${j.translatedQuery})` : '';
      const modeNote = (j.fallbackUnlimited || mode === 'archive') ? ' · Arşiv Modu' : (j.cached ? ' · Kalıcı Önbellek' : '');
      sumEl.textContent = `"${q}"${trNote} için ${ms.items.length} / ${ms.total} eşleşen yayın${modeNote}`;
    }
  } catch (e) {
    if (sumEl) sumEl.textContent = `Hata: ${e.message}`;
    if (!append && grid) {
      grid.innerHTML = `
        <div class="empty-state">
          <div style="font-size:15px;font-weight:700;color:var(--danger);margin-bottom:6px">Arama sırasında hata oluştu</div>
          <div>${esc(e.message)}</div>
        </div>`;
    }
  } finally {
    ms.loading = false;
    if (skel) skel.style.display = 'none';
  }
}

function loadMoreMoments() {
  const ms = getMomentsState();
  if (ms.loading || !ms.hasMore) return;
  if (ms.isFeed) return loadMomentsFeed(true);
  return searchMoments(true, ms.mode || 'auto');
}

function openMomentAt(momentIdx, seekSec = 0) {
  if (!isActiveMember()) {
    openVipModal('Anlar ve Yayın İzleme İçin VIP Üyelik Gerekir', 'Ön izleme modundasınız. Seçili anları oynatmak ve klip indirmek için paket seçin veya @esrabgaaa ile iletişime geçin.');
    return;
  }
  const ms = getMomentsState();
  const it = ms.items[momentIdx];
  if (!it) return;
  let idx = state.items.findIndex(x => x && x.documentId === it.documentId);
  if (idx < 0) {
    idx = state.items.length;
    state.items.push(it);
    if (state.seenIds) state.seenIds.add(it.documentId);
  } else {
    state.items[idx] = it;
  }
  openModal(idx, seekSec);
}

async function enqueueMomentBackup(momentIdx, btnEl) {
  if (!isActiveMember()) {
    openVipModal('Buluta Yedekleme İçin VIP Üyelik Gerekir');
    return;
  }
  const ms = getMomentsState();
  const it = ms.items[momentIdx];
  if (!it) return;
  let idx = state.items.findIndex(x => x && x.documentId === it.documentId);
  if (idx < 0) {
    idx = state.items.length;
    state.items.push(it);
  }
  await enqueueCardBackup(idx, btnEl);
}

function renderMomentCards(items, offset, append) {
  const grid = document.getElementById('momentsGrid');
  if (!grid) return;
  if (!append && !items.length) {
    grid.innerHTML = `
      <div class="empty-state">
        <div style="font-size:15px;font-weight:700;color:var(--text);margin-bottom:6px">Eşleşen an bulunamadı</div>
        <div>Arama kelimesini İngilizce deneyin (örn: working out, dancing, singing) veya hassasiyeti "Geniş Eşleşme" yapın.</div>
      </div>`;
    return;
  }

  const html = items.map((it, i) => {
    const mi = offset + i;
    const f = it.follower || {};
    const pCls = platformClass(f.type);
    const moments = Array.isArray(it.moments) ? it.moments : [];
    const quotes = Array.isArray(it.quotes) ? it.quotes : [];
    const firstSeek = moments.length ? Math.round(moments[0].globalStart || 0) : (quotes.length ? Math.round(quotes[0].globalStart || 0) : 0);
    const thumb = it.momentThumbUrl || it.previewUrl || f.avatarUrl || '';
    const altThumb = it.previewUrl || f.avatarUrl || '';
    const uname = f.username || 'unknown';
    const nick = (f.nickname || '').trim() || `@${uname}`;
    const isFav = isFavoriteCreator(f.type || 'tiktok', uname);

    if (moments.length > 0 || quotes.length > 0) {
      const clipTilesHtml = moments.slice(0, 18).map((m, k) => {
        const st = Math.round(m.globalStart || 0);
        const rawEnd = Math.round(m.globalEnd || 0);
        const en = rawEnd > st ? rawEnd : (st + 12);
        const durSec = Math.max(1, en - st);
        const frameImg = m.frameUrl || it.previewUrl || f.avatarUrl || '';
        const clipUrl = `/api/clip-download/${encodeURIComponent(it.documentId)}?start=${st}&end=${en}&user=${encodeURIComponent(uname)}`;
        return `
          <div class="moment-clip-card">
            <div class="moment-clip-thumb" onclick="openMomentAt(${mi}, ${st})" title="Bu andan itibaren izle (${esc(fmtDuration(st))})">
              <img src="${esc(frameImg)}" alt="An ${k + 1}" loading="lazy" decoding="async" referrerpolicy="no-referrer"
                   onerror="onThumbImgError(this, '${jsEsc(altThumb)}')">
              <div class="moment-clip-play">
                <div class="play-circle" style="width:36px;height:36px">
                  <svg class="icon icon-sm" style="margin-left:2px" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>
                </div>
              </div>
              <span class="moment-clip-dur">${esc(fmtDuration(durSec))}</span>
            </div>
            <div class="moment-clip-foot">
              <div style="min-width:0;cursor:pointer" onclick="openMomentAt(${mi}, ${st})">
                <div style="font-size:12px;font-weight:700;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis">An ${k + 1}</div>
                <div class="mono" style="font-size:11px;color:var(--muted)">${esc(fmtDuration(st))}–${esc(fmtDuration(en))}</div>
              </div>
              <a class="moment-clip-dl" href="${esc(clipUrl)}" onclick="if(!isActiveMember()){event.preventDefault();openVipModal('Klip İndirmek İçin VIP Üyelik Gerekir','Ön izleme modundasınız. Klipleri indirmek için paketlerden birini seçin veya @esrabgaaa ile iletişime geçin.');return false;}" title="Sadece bu anı MP4 klip olarak indir">Klip</a>
            </div>
          </div>
        `;
      }).join('');

      const quotesHtml = quotes.slice(0, 5).map(qItem => {
        const st = Math.round(qItem.globalStart || 0);
        return `
          <div class="moment-quote-text" style="cursor:pointer" onclick="openMomentAt(${mi}, ${st})" title="Bu konuşma anına git">
            "${esc((qItem.text || '').slice(0, 160))}" <span class="mono" style="color:var(--accent-text)">(${esc(fmtDuration(st))})</span>
          </div>
        `;
      }).join('');

      return `
        <article class="moment-row-card" id="m-card-${mi}">
          <div class="moment-row-head">
            <div class="moment-row-meta">
              <div style="cursor:pointer;flex-shrink:0" onclick="quickProfile('${jsEsc(f.type || 'tiktok')}', '${jsEsc(uname)}')" title="@${esc(uname)} profilini aç">
                ${avatarMarkup(f.avatarUrl || thumb, uname, 'av-34')}
              </div>
              <div style="min-width:0;flex:1">
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                  <span style="font-size:15px;font-weight:700;color:var(--text);cursor:pointer" onclick="quickProfile('${jsEsc(f.type || 'tiktok')}', '${jsEsc(uname)}')">${esc(nick)}</span>
                  <span class="badge ${pCls}">${esc((f.type || 'tiktok').toUpperCase())}</span>
                  <span style="font-size:12px;color:var(--muted)">@${esc(uname)}</span>
                  ${f.countryCode ? `<span class="badge badge-mono">${esc(f.countryCode)}</span>` : ''}
                </div>
                ${it.momentTitle ? `<div class="moment-row-title">${esc(it.momentTitle)}</div>` : ''}
                ${it.momentDescription ? `<div class="moment-row-desc">${esc(it.momentDescription)}</div>` : ''}
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:6px">
                  ${moments.length ? `<span class="badge badge-emerald">✦ ${moments.length} Eşleşen An</span>` : ''}
                  ${quotes.length ? `<span class="badge badge-mono">${quotes.length} Replik</span>` : ''}
                  <span class="badge badge-mono">${esc(fmtDuration(it.totalDuration))}</span>
                  <span style="font-size:11.5px;color:var(--muted)">${fmtDate(it.createdAt)}</span>
                </div>
              </div>
            </div>
            <div class="moment-row-actions">
              <button type="button" class="btn btn-primary btn-xs" onclick="openMomentAt(${mi}, ${firstSeek})">
                <svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"></polygon></svg>
                Tam Yayını İzle
              </button>
              <button type="button" class="btn btn-xs" onclick="enqueueMomentBackup(${mi}, this)" title="Kalıcı Buluta Yedekle">Yedekle</button>
              <button type="button" class="btn btn-xs fav-star-btn ${isFav ? 'is-fav' : ''}" onclick="toggleFavoriteCreator('${jsEsc(f.type || 'tiktok')}', '${jsEsc(uname)}', '${jsEsc(nick)}', '${jsEsc(f.avatarUrl || thumb)}', event); this.classList.toggle('is-fav'); this.textContent = this.classList.contains('is-fav') ? '★' : '☆';" title="Favori yayıncılara ekle / çıkar">${isFav ? '★' : '☆'}</button>
              <a class="btn btn-xs" href="/api/download-full/${encodeURIComponent(it.documentId)}?user=${encodeURIComponent(uname)}" title="Tüm Yayını İndir (MP4)">MP4</a>
            </div>
          </div>
          ${moments.length ? `<div class="moment-clips-scroller">${clipTilesHtml}</div>` : ''}
          ${quotesHtml ? `<div style="display:flex;flex-direction:column;gap:6px">${quotesHtml}</div>` : ''}
        </article>
      `;
    }

    return `
      <article class="card" id="m-card-${mi}">
        <div class="thumb-wrap">
          <img class="thumb-img" src="${esc(thumb)}" alt="${esc(uname)}" loading="lazy" decoding="async" referrerpolicy="no-referrer"
               onerror="onThumbImgError(this, '${jsEsc(altThumb)}')">
          <div class="thumb-scrim"></div>
          <div class="thumb-overlay" onclick="openMomentAt(${mi}, ${firstSeek})">
            <div class="play-circle">
              <svg class="icon icon-lg" style="margin-left:2px" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>
            </div>
          </div>
          <div class="badge-tl">
            <span class="badge ${pCls}">${esc((f.type || 'tiktok').toUpperCase())}</span>
          </div>
          <div class="badge-br">
            <span class="badge badge-mono">${esc(fmtDuration(it.totalDuration))}</span>
          </div>
        </div>

        <div class="card-footer">
          <div class="card-row">
            <div class="creator-trigger" onclick="quickProfile('${jsEsc(f.type || 'tiktok')}', '${jsEsc(uname)}')" title="@${esc(uname)} profilini aç">
              ${avatarMarkup(f.avatarUrl || thumb, uname, 'av-34')}
              <div style="min-width:0">
                <div class="creator-handle">@${esc(uname)}</div>
                <div class="card-subline">
                  <span>${fmtDate(it.createdAt)}</span>
                  <span>·</span>
                  <span class="mono">${it.viewsCount || 0} izlenme</span>
                </div>
              </div>
            </div>
            <div class="card-quick-btns">
              <button type="button" class="btn btn-primary btn-icon-sm" onclick="openMomentAt(${mi}, ${firstSeek})" title="Başlat">
                <svg class="icon icon-sm" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"></polygon></svg>
              </button>
              <button type="button" class="btn btn-icon-sm" onclick="enqueueMomentBackup(${mi}, this)" title="Kalıcı Buluta Yedekle">
                <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
              </button>
              <a class="btn btn-icon-sm" href="/api/download-full/${encodeURIComponent(it.documentId)}?user=${encodeURIComponent(uname)}" title="Tüm Yayını İndir (MP4)">
                <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
              </a>
            </div>
          </div>
        </div>
      </article>
    `;
  }).join('');

  if (append) {
    grid.insertAdjacentHTML('beforeend', html);
  } else {
    grid.innerHTML = html;
  }
}

// Global & Cinema Modal Keyboard Shortcuts
document.addEventListener('keydown', e => {
  const sidebarOpen = document.getElementById('sidebar')?.classList.contains('open');
  if (sidebarOpen && e.key === 'Escape') {
    toggleMobileSidebar(false);
    return;
  }

  const vipOpen = document.getElementById('vipModalBackdrop')?.classList.contains('open');
  if (vipOpen && e.key === 'Escape') {
    closeVipModal();
    return;
  }

  const modalOpen = document.getElementById('modalBackdrop').classList.contains('open');
  if (modalOpen) {
    if (e.key === 'Escape') {
      closeModal();
    } else if (e.key === 'ArrowRight') {
      const v = document.getElementById('modalVideo');
      if (v) v.currentTime = (v.currentTime || 0) + 10;
    } else if (e.key === 'ArrowLeft') {
      const v = document.getElementById('modalVideo');
      if (v) v.currentTime = Math.max(0, (v.currentTime || 0) - 10);
    } else if (e.key === 'n' || e.key === 'N') {
      stepModal(1);
    } else if (e.key === 'p' || e.key === 'P') {
      stepModal(-1);
    } else if (e.key === 'f' || e.key === 'F') {
      const v = document.getElementById('modalVideo');
      if (v && v.requestFullscreen) v.requestFullscreen().catch(() => {});
    }
    return;
  }

  const tag = (e.target && e.target.tagName) || '';
  if (e.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) {
    e.preventDefault();
    const inp = document.getElementById('inpQuery');
    if (inp) {
      inp.focus();
      inp.select();
    }
  }
});

window.addEventListener('DOMContentLoaded', async () => {
  applyTheme(getTheme());
  loadSavedStorage();

  const sentinel = document.getElementById('scrollSentinel');
  if (sentinel && 'IntersectionObserver' in window) {
    const obs = new IntersectionObserver(entries => {
      if (entries[0].isIntersecting && state.autoInfinite && state.hasMore && !state.loading && !state.bulkLoading && !['cloud', 'vault', 'saved', 'moments', 'pricing'].includes(state.mode)) {
        loadNextPage();
      }
    }, { rootMargin: '450px' });
    obs.observe(sentinel);
  }

  await loadCurrentUser();

  setTimeout(() => {
    if (isActiveMember() && state.mode !== 'cloud') loadTrackedCreators();
  }, 120);
  setTimeout(() => {
    if (isActiveMember() && state.mode !== 'cloud') loadDirectStatus(true);
  }, 280);
  setTimeout(() => {
    if (isActiveMember() && state.mode !== 'vault') loadVaultStatus(true);
  }, 460);
  setTimeout(() => {
    if (state.mode !== 'moments') loadMomentsCount(false);
  }, 640);

  const params = new URLSearchParams(window.location.search);
  const deepTab = (params.get('tab') || '').trim();
  if (deepTab === 'pricing') {
    switchNav('pricing');
    return;
  }
  if (deepTab === 'moments') {
    switchNav('moments');
    const mq = (params.get('q') || '').trim();
    if (mq) quickMomentSearch(mq);
    return;
  }
  if (deepTab === 'vault') {
    if (params.get('gdrive') === 'connected') {
      showToast('Google Drive bağlantısı başarıyla tamamlandı!');
    } else if (params.get('gdrive_err')) {
      showToast('Google Drive hatası: ' + params.get('gdrive_err'), true);
    }
    switchNav('vault');
    return;
  }
  if (deepTab === 'cloud') {
    switchNav('cloud');
    return;
  }
  if (deepTab === 'saved') {
    switchNav('saved');
    return;
  }

  const deepUser = (params.get('u') || '').trim();
  if (deepUser) {
    quickProfile((params.get('type') || 'tiktok').trim(), deepUser);
    return;
  }

  // Real Home Page on Boot (never hardcode any creator profile!)
  switchNav('home');
});
