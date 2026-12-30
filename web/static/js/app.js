const TRANSLATIONS = Object.assign({}, window.REVIVAX_TRANSLATIONS || {});
const LANGUAGE_CODES = { 'pt-BR': 'PT-BR', 'pt-PT': 'PT-PT', en: 'EN', es: 'ES' };
const colorPreference = matchMedia('(prefers-color-scheme: light)');
const desktopNavigation = matchMedia('(min-width: 1000px)');
const FILE_CATEGORIES = {
  document: ['documents', 'fa-file-lines'],
  development: ['development', 'fa-code'],
  database: ['databases', 'fa-database'],
  image: ['images', 'fa-image'],
  design: ['design', 'fa-pen-ruler'],
  audio: ['audio', 'fa-music'],
  video: ['videos', 'fa-video'],
  archive: ['archives', 'fa-file-zipper'],
  disk: ['disk', 'fa-hard-drive'],
  system: ['system', 'fa-cubes'],
  other: ['other', 'fa-file'],
};
const savedLanguage = localStorage.getItem('revivax-lang');
let currentLang = Object.hasOwn(LANGUAGE_CODES, savedLanguage) ? savedLanguage : 'pt-BR';

function formatTranslation(template, params = {}) {
  return String(template).replace(/\{(\w+)\}/g, (_, key) => params[key] ?? `{${key}}`);
}

function t(key, params = {}) {
  const value = (TRANSLATIONS[currentLang] && TRANSLATIONS[currentLang][key])
    || (TRANSLATIONS['pt-BR'] && TRANSLATIONS['pt-BR'][key])
    || key;
  return formatTranslation(value, params);
}

function applyTranslations() {
  document.title = t('meta.title');
  document.querySelectorAll('[data-i18n]').forEach(el => {
    el.textContent = t(el.dataset.i18n);
  });

  document.querySelectorAll('[data-i18n-label]').forEach(el => {
    el.setAttribute('aria-label', t(el.dataset.i18nLabel));
  });

  document.getElementById('catalog-search').placeholder = t('catalog.search');
  const folderInput = document.getElementById('scan-folder-path');
  if (folderInput) folderInput.placeholder = t(usesWindowsPaths ? 'recovery.folderPlaceholder' : 'recovery.pathPlaceholder');
  const recoveryOutput = document.getElementById('recovery-output-dir');
  if (recoveryOutput) recoveryOutput.placeholder = t(usesWindowsPaths ? 'image.outputPlaceholder' : 'recovery.destinationPlaceholder');

  const browseBtn = folderInput?.parentElement?.querySelector('button');
  if (browseBtn) {
    browseBtn.title = t('recovery.browseFolder');
    browseBtn.setAttribute('aria-label', t('recovery.browseFolder'));
  }

  const imageDirInput = document.getElementById('forensic-image-dir');
  if (imageDirInput) imageDirInput.placeholder = t(usesWindowsPaths ? 'image.outputPlaceholder' : 'recovery.destinationPlaceholder');
  const imageBrowseBtn = document.getElementById('browse-image-folder-btn');
  if (imageBrowseBtn) {
    imageBrowseBtn.title = t('image.selectFolder');
    imageBrowseBtn.setAttribute('aria-label', t('image.selectFolder'));
  }

  const driveSelect = document.getElementById('scan-drive');
  if (driveSelect) driveSelect.title = t('recovery.selectDrive');
  const modeSelect = document.getElementById('scan-mode');
  if (modeSelect) modeSelect.title = t('recovery.mode');
  const selectAllInput = document.getElementById('select-all');
  if (selectAllInput) {
    selectAllInput.title = t('recovery.selectPage');
    selectAllInput.setAttribute('aria-label', t('recovery.selectPage'));
  }

  renderFolderScanLegend();
  if (lastScanProgress) updateScanUI(lastScanProgress);
  if (isScanning) renderScanControlStatus(scanControlStatus);
}

function updateLanguageUI() {
  document.getElementById('lang-code').textContent = LANGUAGE_CODES[currentLang];
  document.documentElement.lang = currentLang;
  document.querySelectorAll('#lang-menu button').forEach(button => {
    const active = button.lang === currentLang;
    button.classList.toggle('active', active);
    button.setAttribute('aria-pressed', String(active));
  });
}

function updateThemeControl() {
  const control = document.getElementById('theme-toggle');
  const dark = document.documentElement.dataset.theme === 'dark';
  control.querySelector('i').className = dark ? 'fas fa-sun' : 'fas fa-moon';
  const label = t(dark ? 'theme.light' : 'theme.dark');
  control.title = label;
  control.setAttribute('aria-label', label);
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  updateThemeControl();
}

function toggleTheme() {
  const theme = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  localStorage.setItem('revivax-theme', theme);
  applyTheme(theme);
}

colorPreference.addEventListener('change', event => {
  if (!localStorage.getItem('revivax-theme')) applyTheme(event.matches ? 'light' : 'dark');
});

function setLanguage(lang) {
  currentLang = lang;
  localStorage.setItem('revivax-lang', currentLang);
  updateLanguageUI();
  setLangMenu(false);
  document.getElementById('lang-btn').focus();
  closeMobileNav();
  applyTranslations();
  updateThemeControl();
  setScanSource(document.getElementById('scan-source').value);
  updateDriveSelect();
  updateFileTypesFilter();
  renderFileCatalog();
  updateRecoverButton();
  if (!document.getElementById('scan-results').classList.contains('hidden')) displayScanResults();
  if (state.currentSection === 'smart') loadSmartData();
  if (state.currentSection === 'logs') loadLogs();
  if (state.currentSection === 'sessions') loadSessions(sessionPage);
  if (state.currentSection === 'dashboard') loadDashboardStats();
}

function toggleLangMenu() {
  const open = !document.getElementById('lang-menu').classList.contains('open');
  setLangMenu(open);
  if (open) document.querySelector('#lang-menu .active')?.focus();
}

function setLangMenu(open) {
  document.getElementById('lang-menu').classList.toggle('open', open);
  document.getElementById('lang-btn').setAttribute('aria-expanded', String(open));
}

function setMobileNav(open) {
  const panel = document.getElementById('mobile-nav-panel');
  const button = document.getElementById('mobile-nav-toggle');
  panel.classList.toggle('open', open);
  button.querySelector('i').className = open ? 'fas fa-xmark' : 'fas fa-bars';
  button.setAttribute('aria-expanded', String(open));
}

function toggleMobileNav(event) {
  event.stopPropagation();
  const open = !document.getElementById('mobile-nav-panel').classList.contains('open');
  setMobileNav(open);
  if (open) document.querySelector('.nav-btn[aria-current="page"]')?.focus();
}

function closeMobileNav() {
  setMobileNav(false);
}

document.addEventListener('click', e => {
  const dropdown = document.querySelector('.lang-dropdown');
  if (dropdown && !dropdown.contains(e.target)) {
    setLangMenu(false);
  }

  const resultsMenu = document.getElementById('results-filter-menu');
  const resultsToggle = document.getElementById('results-filter-toggle');
  if (
    resultsMenu && resultsToggle
    && !resultsMenu.contains(e.target)
    && !resultsToggle.contains(e.target)
  ) {
    closeResultsMenu();
  }

  const mobilePanel = document.getElementById('mobile-nav-panel');
  const mobileButton = document.getElementById('mobile-nav-toggle');
  if (mobilePanel && mobileButton && !mobilePanel.contains(e.target) && !mobileButton.contains(e.target)) {
    closeMobileNav();
  }
});

desktopNavigation.addEventListener('change', closeMobileNav);

document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  for (const [panel, button, close] of [
    ['lang-menu', 'lang-btn', setLangMenu],
    ['results-filter-menu', 'results-filter-toggle', closeResultsMenu],
    ['mobile-nav-panel', 'mobile-nav-toggle', closeMobileNav],
  ]) {
    const control = document.getElementById(button);
    if (control.getAttribute('aria-expanded') !== 'true') continue;
    close(false);
    control.focus();
    event.preventDefault();
    break;
  }
});

const state = {
  currentSection: 'dashboard',
  drives: [],
  fileTypes: {},
  extensionCategories: new Map(),
  scanResults: [],
  selectedFiles: new Set(),
  currentJob: null,
  currentScanMeta: null,
};
// UI State globais
let isScanning = false;
let activeImageJob = null;
let pendingImage = null;
let scanEventSource = null; // SSE (Server Sent Events)
let recoveryResultsPollTimer = null;
let activeScanViewToken = 0;
document.addEventListener('DOMContentLoaded', () => {
  updateLanguageUI();
  applyTranslations();
  updateThemeControl();
  initApp();
  setScanSource(document.getElementById('scan-source')?.value || 'drive');
  const yearEl = document.getElementById('footer-year');
  if (yearEl) yearEl.textContent = new Date().getFullYear();
});

async function initApp() {
  try {
    setupEventListeners();
    await Promise.all([loadFileTypes(), loadDashboardStats()]);
  } catch (error) {
    showToast(t('toast.initError', { message: error.message }), 'error');
  }
}

function setupEventListeners() {
  document.getElementById('catalog-search').addEventListener('input', renderFileCatalog);
  document.getElementById('select-all')?.addEventListener('change', e => {
    setPageSelection(e.target.checked);
  });
  document.getElementById('scan-drive')?.addEventListener('change', e => {
    toggleForensicImageOptions();
    e.target.value ? loadRecoveryEstimate(e.target.value)
                   : document.getElementById('estimate-container')?.classList.add('hidden');
  });
  document.getElementById('scan-folder-path')?.addEventListener('input', () => {
    renderFolderScanLegend();
  });
  document.getElementById('scan-mode')?.addEventListener('change', () => {
    renderFolderScanLegend();
    updateRawFragmentsOption();
  });
}

function translateCategory(category) {
  return t(`category.${FILE_CATEGORIES[category]?.[0] || 'other'}`);
}

function getEstimateDescription(estimate) {
  const chance = estimate?.recovery_chance;
  if (chance === 'high') return t('estimate.desc.high');
  if (chance === 'medium') return t('estimate.desc.medium');
  if (chance === 'low') return t('estimate.desc.low');
  return t('estimate.desc.unknown');
}

const usesWindowsPaths = document.documentElement.dataset.windowsPaths === 'true';

function normalizePathForMatch(path) {
  const value = String(path || '');
  if (usesWindowsPaths) return value.replace(/\//g, '\\').replace(/\\+$/, '').toUpperCase();
  return value.replace(/\/+$/, '') || (value.startsWith('/') ? '/' : '');
}

function findDriveForPath(path) {
  const normalizedPath = normalizePathForMatch(path);
  if (!normalizedPath) return null;
  let bestMatch = null;
  state.drives.forEach(drive => {
    const mountpoint = normalizePathForMatch(drive.mountpoint || drive.device);
    if (!mountpoint) return;
    const prefix = usesWindowsPaths ? mountpoint + '\\' : (mountpoint === '/' ? '/' : mountpoint + '/');
    if (normalizedPath === mountpoint || normalizedPath.startsWith(prefix)) {
      const bestLen = bestMatch ? normalizePathForMatch(bestMatch.mountpoint || bestMatch.device).length : -1;
      if (mountpoint.length > bestLen) {
        bestMatch = drive;
      }
    }
  });
  return bestMatch;
}

function getFolderScanPreviewContext() {
  const folderPath = document.getElementById('scan-folder-path')?.value?.trim() || '';
  const requestedMode = document.getElementById('scan-mode')?.value || 'quick';
  const drive = folderPath ? findDriveForPath(folderPath) : null;
  const filesystem = String(drive?.fstype || '').toUpperCase();
  const supportsDeepFolderScan = usesWindowsPaths && filesystem === 'NTFS';
  return {
    source_kind: 'folder',
    filesystem,
    supports_deep_folder_scan: supportsDeepFolderScan,
    requested_mode: requestedMode,
    effective_mode: requestedMode === 'deep' && supportsDeepFolderScan ? 'deep' : 'quick',
    strategy: requestedMode === 'deep' && supportsDeepFolderScan ? 'ntfs_mft' : 'filesystem_walk',
    note_code: requestedMode === 'deep'
      ? (supportsDeepFolderScan ? 'folder_ntfs_metadata' : 'folder_deep_unsupported')
      : 'folder_accessible_files',
    path_selected: Boolean(folderPath),
  };
}

function getFolderLegendContent(context) {
  if (!context?.path_selected) {
    return {
      tone: 'primary',
      title: t('recovery.folderLegendTitle'),
      body: t('recovery.folderLegendPending'),
    };
  }

  const filesystemHint = t('recovery.folderLegendFilesystem', {
    filesystem: context.filesystem || t('common.unknown'),
  });

  if (context.note_code === 'folder_ntfs_metadata') {
    return {
      tone: 'success',
      title: t('recovery.folderLegendNtfsTitle'),
      body: `${filesystemHint} ${t('recovery.folderLegendDeepNtfs')}`,
    };
  }

  if (context.note_code === 'folder_deep_unsupported') {
    return {
      tone: 'warning',
      title: t('recovery.folderLegendFallbackTitle'),
      body: `${filesystemHint} ${t(usesWindowsPaths ? 'recovery.folderLegendDeepUnsupported' : 'recovery.mountedVolumeLimit')}`,
    };
  }

  if (context.note_code === 'folder_deep_permission_fallback') {
    return {
      tone: 'warning',
      title: t('recovery.folderLegendPermissionTitle'),
      body: `${filesystemHint} ${t('recovery.folderLegendPermissionFallback')}`,
    };
  }

  return {
    tone: 'primary',
    title: t('recovery.folderLegendTitle'),
    body: `${filesystemHint} ${t('recovery.folderLegendQuick')}`,
  };
}

function renderFolderScanLegend(context = null) {
  const container = document.getElementById('folder-scan-note');
  const titleEl = document.getElementById('folder-scan-note-title');
  const bodyEl = document.getElementById('folder-scan-note-body');
  const source = document.getElementById('scan-source')?.value || 'drive';
  if (!container || !titleEl || !bodyEl) return;

  if (source !== 'folder') {
    container.classList.add('hidden');
    return;
  }

  const previewContext = getFolderScanPreviewContext();
  const legendContext = context || (previewContext.path_selected ? previewContext : state.currentScanMeta?.scanContext || previewContext);
  const content = getFolderLegendContent(legendContext);

  container.classList.remove('hidden', 'border-primary/30', 'bg-primary/10', 'border-success/30', 'bg-success/10', 'border-warning/30', 'bg-warning/10');
  titleEl.classList.remove('text-primary', 'text-success', 'text-warning');

  if (content.tone === 'success') {
    container.classList.add('border-success/30', 'bg-success/10');
    titleEl.classList.add('text-success');
  } else if (content.tone === 'warning') {
    container.classList.add('border-warning/30', 'bg-warning/10');
    titleEl.classList.add('text-warning');
  } else {
    container.classList.add('border-primary/30', 'bg-primary/10');
    titleEl.classList.add('text-primary');
  }

  titleEl.textContent = content.title;
  bodyEl.textContent = content.body;
}

function getLocalizedProgressMessage(progress) {
  if (!progress) return t('scan.inProgress');
  if (progress.status === 'paused') return t('scan.paused');
  if (progress.status === 'completed') return t('scan.completedToast', { count: progress.files_found || 0 });
  if (progress.status === 'stopping') return t('scan.stopping');
  if (progress.status === 'stopped') return t('scan.partialResults', { count: progress.files_found || 0 });
  if (progress.status === 'error') return t('scan.failed');
  if (progress.status === 'scanning') return t('scan.scanningSummary', { count: progress.files_found || 0 });
  return t('scan.inProgress');
}

function sanitizeImageNamePart(value) {
  return String(value || 'source')
    .replace(/^[\\/.]+/, '')
    .replace(/[:\\/\s]+/g, '_')
    .replace(/[^A-Za-z0-9_.-]/g, '_')
    .replace(/_+/g, '_')
    .replace(/^_+|_+$/g, '')
    || 'source';
}

function buildForensicImagePath(source, outputDir) {
  const stamp = new Date().toISOString().replace(/[-:.]/g, '').replace('T', '_');
  const sourceName = sanitizeImageNamePart(source);
  const separator = usesWindowsPaths ? '\\' : '/';
  const root = usesWindowsPaths ? outputDir.replace(/[\\/]+$/, '') : outputDir.replace(/\/+$/, '');
  return `${root}${separator}revivax_${sourceName}_${stamp}.img`;
}

function showSection(sectionName) {
  const section = document.getElementById(`${sectionName}-section`);
  if (!section) return;
  const changed = state.currentSection !== sectionName;
  state.currentSection = sectionName;
  closeMobileNav();
  document.querySelectorAll('.nav-btn').forEach(button => {
    if (button.dataset.section === sectionName) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  });
  document.querySelectorAll('.section').forEach(item => item.classList.toggle('hidden', item !== section));
  if (changed) window.scrollTo(0, 0);
  section.querySelector('h1')?.focus({ preventScroll: true });
  if (sectionName === 'smart') loadSmartData();
  else if (sectionName === 'logs') loadLogs();
  else if (sectionName === 'sessions') loadSessions(sessionPage);
  else if (sectionName === 'dashboard') loadDashboardStats();
}

function openHelp(topic) {
  showSection('help');
  const details = document.getElementById(`help-${topic}`);
  if (!details) return;
  details.open = true;
  details.querySelector('summary')?.focus();
  details.scrollIntoView({ block: 'nearest' });
}

async function apiGet(endpoint) {
  try {
    const r = await fetch(`/api${endpoint}`, {
      cache: 'no-store',
      headers: { 'X-RevivaX-Lang': currentLang },
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return await r.json();
  } catch (error) {
    if (error.message.includes('Failed to fetch') || error.name === 'TypeError') {
      showToast(t('api.offlineLost'), 'error');
    }
    throw error;
  }
}
async function apiPost(endpoint, data = {}) {
  try {
    const r = await fetch(`/api${endpoint}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-RevivaX-Lang': currentLang,
      },
      body: JSON.stringify(data)
    });
    const response = await r.json().catch(() => null);
    if (!r.ok) throw new Error(response?.error || `HTTP ${r.status}`);
    return response;
  } catch (error) {
    if (error.message.includes('Failed to fetch') || error.name === 'TypeError') {
      showToast(t('api.offlineAbort'), 'error');
    }
    throw error;
  }
}

async function loadDashboardStats() {
  try {
    // Always sync banner with current scan status when dashboard is opened
    try {
      const progRes = await apiGet('/scan/progress');
      if (progRes.success) {
        updateDashboardScanBanner(progRes.progress);
      }
    } catch (_) { /* ignore if no scan endpoint */ }

    await loadDrives();

    const smartRes = await apiGet('/smart');
    const smartStatus = document.getElementById('smart-status');
    if (smartRes.success && smartRes.available) {
      document.getElementById('healthy-drives').textContent = smartRes.data.healthy;
      document.getElementById('warning-drives').textContent = smartRes.data.warning;
      if (smartRes.data.critical > 0) {
        smartStatus.className = 'status-pill tone-danger';
        smartStatus.textContent = t('smart.critical');
      } else if (smartRes.data.warning > 0) {
        smartStatus.className = 'status-pill tone-warning';
        smartStatus.textContent = t('smart.warning');
      } else {
        smartStatus.className = 'status-pill tone-success';
        smartStatus.textContent = t('common.available');
      }
    } else {
      document.getElementById('healthy-drives').textContent = '-';
      document.getElementById('warning-drives').textContent = '-';
      smartStatus.className = 'status-pill';
      smartStatus.textContent = t('common.unavailable');
    }

    const recoveryRes = await apiGet('/recover/results');
    if (recoveryRes.success) document.getElementById('recovered-files').textContent = recoveryRes.successful || 0;
  } catch (error) {
    console.error('Erro ao carregar estatísticas:', error);
  }
}

async function loadDrives() {
  try {
    const response = await apiGet('/drives');
    if (response.success) {
      state.drives = response.drives;
      document.getElementById('total-drives').textContent = state.drives.length;
      updateDriveSelect();
      renderFolderScanLegend();
    }
  } catch (error) { console.error('Erro ao carregar drives:', error); }
}

function updateDriveSelect() {
  const select = document.getElementById('scan-drive');
  if (!select) return;
  const previousValue = select.value;
  select.innerHTML = `<option value="">${t('recovery.selectDrive')}</option>`;
  state.drives.forEach(drive => {
    const opt = document.createElement('option');
    opt.value = drive.scan_target || drive.device || drive.mountpoint;
    opt.dataset.rawDevice = String(Boolean(drive.raw_device));
    const totalGB = drive.total ? (drive.total / 1024 / 1024 / 1024).toFixed(1) : '?';
    const freeGB  = drive.free  ? (drive.free  / 1024 / 1024 / 1024).toFixed(1) : '?';
    const mp = drive.mountpoint ? drive.mountpoint.replace(/\\$/, '') : null;
    const label = drive.raw_device && !mp
      ? `${drive.device} — ${drive.label || t('recovery.drive')} · ${totalGB} GB`
      : mp ? `${mp} — ${freeGB} GB / ${totalGB} GB`
                     : `${drive.device} — ${freeGB} GB / ${totalGB} GB`;
    opt.textContent = drive.is_system ? `⚙️ ${label} [${t('smart.systemDrive')}]` : label;
    opt.selected = opt.value === previousValue;
    select.appendChild(opt);
  });
  toggleForensicImageOptions();
}

async function loadFileTypes() {
  try {
    const response = await apiGet('/file-types');
    if (response.success) {
      state.fileTypes = response.categories;
      state.extensionCategories = new Map(
        Object.entries(state.fileTypes).flatMap(([category, items]) => items.map(item => [item.extension, category]))
      );
      updateFileTypesFilter();
      renderFileCatalog();
    }
  } catch (error) { console.error('Erro ao carregar tipos:', error); }
}

function updateFileTypesFilter() {
  const container = document.getElementById('file-types-container');
  if (!container) return;
  const previousSelection = new Set(
    Array.from(document.querySelectorAll('.file-type-checkbox:checked')).map(cb => cb.value)
  );
  const selectAll = previousSelection.size === 0 || previousSelection.has('all');
  container.innerHTML = '';
  const allLabel = document.createElement('label');
  allLabel.className = 'inline-flex items-center px-3 py-1 bg-primary/20 text-primary rounded-full text-sm cursor-pointer hover:bg-primary/30 transition';
  allLabel.innerHTML = `<input type="checkbox" value="all" ${selectAll ? 'checked' : ''} class="mr-2 file-type-checkbox" onchange="toggleAllFileTypes(this)">${t('filter.allTypes')}`;
  container.appendChild(allLabel);
  Object.keys(FILE_CATEGORIES).forEach(cat => {
    if (state.fileTypes[cat]) {
      const label = document.createElement('label');
      label.className = 'inline-flex items-center px-3 py-1 bg-gray-800 text-gray-300 rounded-full text-sm cursor-pointer hover:bg-gray-700 transition';
      label.innerHTML = `<input type="checkbox" value="${cat}" ${previousSelection.has(cat) ? 'checked' : ''} class="mr-2 file-type-checkbox" onchange="updateFileTypeSelection()"> <i class="fas ${FILE_CATEGORIES[cat][1]} mr-1" aria-hidden="true"></i> ${translateCategory(cat)}`;
      container.appendChild(label);
    }
  });
}

function getCategoryByExtension(extension) {
  return state.extensionCategories.get(String(extension || '').toLowerCase()) || 'other';
}

function renderFileCatalog() {
  const catalog = document.getElementById('catalog-groups');
  const query = document.getElementById('catalog-search').value.trim().toLocaleLowerCase();
  const groups = [];
  for (const category of Object.keys(FILE_CATEGORIES)) {
    const items = (state.fileTypes[category] || []).filter(item => (
      [item.extension, `.${item.extension}`, item.name, ...(item.basenames || [])]
        .some(value => value.toLocaleLowerCase().includes(query))
    ));
    if (!items.length) continue;
    const chips = items.map(item => {
      const label = item.basenames?.length ? item.name : `.${item.extension}`;
      const method = ['signature', 'identification'].includes(item.detection) ? item.detection : 'metadata';
      return `<li class="catalog-item" title="${escapeHtml(item.name).replaceAll('"', '&quot;')}">
        <code>${escapeHtml(label)}</code>
        <span class="catalog-method" data-method="${method}">${t(`catalog.${method}`)}</span>
      </li>`;
    }).join('');
    groups.push(`<section class="catalog-group">
      <h3 class="field-label">${translateCategory(category)} <small>(${items.length})</small></h3>
      <ul class="catalog-list">${chips}</ul>
    </section>`);
  }
  catalog.innerHTML = groups.join('') || `<p class="text-sm text-gray-400">${t(query ? 'catalog.noMatch' : 'catalog.empty')}</p>`;
}

function closeResultsMenu() {
  const menu = document.getElementById('results-filter-menu');
  const toggle = document.getElementById('results-filter-toggle');
  if (menu) menu.classList.add('hidden');
  if (toggle) toggle.setAttribute('aria-expanded', 'false');
}

function toggleResultsMenu(event = null) {
  event?.stopPropagation();
  const menu = document.getElementById('results-filter-menu');
  const toggle = document.getElementById('results-filter-toggle');
  if (!menu || !toggle) return;
  const willOpen = menu.classList.contains('hidden');
  menu.classList.toggle('hidden', !willOpen);
  toggle.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
}
function toggleAllFileTypes(cb) {
  // 'Todos' marcado → desmarca todos os individuais
  // 'Todos' desmarcado → não marca nada (estado limpo)
  document.querySelectorAll('.file-type-checkbox').forEach(c => {
    if (c !== cb) c.checked = false;
  });
}
function updateFileTypeSelection() {
  // Ao marcar qualquer categoria individual, desmarca 'Todos'
  const allCb = document.querySelector('.file-type-checkbox[value="all"]');
  if (allCb) allCb.checked = false;
}
function getSelectedFileTypes() {
  const types = [];
  document.querySelectorAll('.file-type-checkbox:checked').forEach(cb => {
    if (cb.value === 'all') return;
    const cat = state.fileTypes[cb.value];
    if (cat) cat.forEach(fileType => types.push(fileType.extension));
  });
  return types.length > 0 ? types : null;
}

async function loadRecoveryEstimate(drive) {
  try {
    const response = await apiPost('/estimate', { drive });
    if (response.success) {
      const container = document.getElementById('estimate-container');
      const text = document.getElementById('estimate-text');
      const badge = document.getElementById('estimate-badge');
      container.classList.remove('hidden');
      text.textContent = getEstimateDescription(response.estimate);
      const chance = response.estimate.recovery_chance;
      if (chance === 'high') {
        badge.className = 'px-3 py-1 rounded-full text-sm font-medium bg-success/20 text-success';
        badge.textContent = t('estimate.high');
      } else if (chance === 'medium') {
        badge.className = 'px-3 py-1 rounded-full text-sm font-medium bg-warning/20 text-warning';
        badge.textContent = t('estimate.medium');
      } else if (chance === 'low') {
        badge.className = 'px-3 py-1 rounded-full text-sm font-medium bg-danger/20 text-danger';
        badge.textContent = t('estimate.low');
      } else {
        badge.className = 'px-3 py-1 rounded-full text-sm font-medium bg-gray-700 text-gray-400';
        badge.textContent = t('estimate.unknown');
      }
    }
  } catch (error) { console.error('Erro ao carregar estimativa:', error); }
}

function resetRecoveryResultsPolling() {
  if (recoveryResultsPollTimer) {
    clearTimeout(recoveryResultsPollTimer);
    recoveryResultsPollTimer = null;
  }
}

function clearLocalScanState({ preserveControls = true } = {}) {
  activeScanViewToken += 1;
  state.currentJob = null;
  state.currentScanMeta = null;
  state.scanResults = [];
  lastScanProgress = null;
  state.selectedFiles.clear();
  currentSelectionFilter = 'all';
  document.getElementById('result-query').value = '';
  resultState = 'all';
  document.getElementById('result-discovery').value = 'all';
  document.getElementById('result-min').value = '';
  document.getElementById('result-max').value = '';
  currentSelectionSort = 'confidence_desc';
  currentPage = 1;
  resetRecoveryResultsPolling();
  closeResultsMenu();

  document.getElementById('scan-results')?.classList.add('hidden');
  document.getElementById('scan-progress')?.classList.add('hidden');
  document.getElementById('scan-live-counts')?.remove();

  const tbody = document.getElementById('results-table-body');
  if (tbody) {
    tbody.innerHTML = `<tr><td colspan="7" class="px-4 py-8 text-center text-gray-500">${t('scan.noFiles')}</td></tr>`;
  }

  const progressBar = document.getElementById('progress-bar');
  const progressMsg = document.getElementById('progress-message');
  const progressPct = document.getElementById('progress-percent');
  if (progressBar) {
    progressBar.style.width = '0%';
    progressBar.parentElement.setAttribute('aria-valuenow', '0');
  }
  if (progressMsg) progressMsg.textContent = t('scan.waiting');
  if (progressPct) progressPct.textContent = '0%';

  updatePageCheckbox([]);
  const resultsMeta = document.getElementById('scan-results-meta');
  if (resultsMeta) {
    resultsMeta.textContent = '';
    resultsMeta.classList.add('hidden');
  }

  renderPager('results-pager', 1, 0, itemsPerPage, goToPage);
  updateRecoverButton();
  hideScanBanner();
  renderFolderScanLegend();

  if (preserveControls) {
    restoreScanActionButtons();
  }
}

function restoreScanActionButtons() {
  const pauseBtn = document.getElementById('pause-btn');
  const stopBtn = document.getElementById('stop-btn');
  if (pauseBtn) {
    pauseBtn.disabled = false;
    pauseBtn.dataset.paused = 'false';
    pauseBtn.onclick = pauseScan;
    pauseBtn.innerHTML = `<i class="fas fa-pause mr-1"></i>${t('recovery.pause')}`;
    pauseBtn.className = 'px-4 py-2 bg-warning/20 hover:bg-warning/30 text-warning rounded-lg text-sm font-medium transition';
  }
  if (stopBtn) {
    stopBtn.disabled = false;
    stopBtn.onclick = stopScan;
    stopBtn.innerHTML = `<i class="fas fa-stop mr-1"></i>${t('recovery.stop')}`;
    stopBtn.className = 'px-4 py-2 bg-danger/20 hover:bg-danger/30 text-danger rounded-lg text-sm font-medium transition';
  }
}

async function resetScanState({ clearServer = false, preserveControls = true } = {}) {
  if (scanEventSource) { scanEventSource.close(); scanEventSource = null; }
  isScanning = false;

  if (clearServer) {
    try {
      await apiPost('/scan/reset');
    } catch (error) {
      console.warn('Falha ao limpar estado da varredura no backend:', error);
    }
  }

  clearLocalScanState({ preserveControls });
  document.getElementById('recovery-errors')?.classList.add('hidden');
  document.getElementById('recovery-repair-summary')?.classList.add('hidden');
}

async function prepareNewScan() {
  await resetScanState({ clearServer: true });
  showSection('recovery');
}

function isForensicImageFirstEnabled() {
  const choice = document.getElementById('forensic-image-first');
  return Boolean(choice?.checked && isPhysicalDriveSelected());
}

function isPhysicalDriveSelected() {
  const option = document.getElementById('scan-drive')?.selectedOptions[0];
  return option?.dataset.rawDevice === 'true';
}

function toggleForensicImageOptions() {
  const scanSource = document.getElementById('scan-source')?.value || 'drive';
  const panel = document.getElementById('forensic-image-panel');
  const options = document.getElementById('forensic-image-options');
  const checkbox = document.getElementById('forensic-image-first');
  const enabled = scanSource === 'drive' && isPhysicalDriveSelected();

  if (!panel || !options || !checkbox) return;
  panel.classList.toggle('hidden', !enabled);
  checkbox.disabled = !enabled;
  options.classList.toggle('hidden', !enabled || !checkbox.checked);
}

function updateRawFragmentsOption() {
  const checkbox = document.getElementById('include-raw-fragments');
  const visible = document.getElementById('scan-source').value === 'folder'
    && document.getElementById('scan-mode').value === 'deep';
  document.getElementById('raw-fragments-panel').classList.toggle('hidden', !visible);
  checkbox.disabled = !visible || isScanning;
  if (!visible) checkbox.checked = false;
}

async function browseImageFolderNative() {
  try {
    showToast(t('browse.opening'), 'info');
    const res = await apiPost('/browse-folder', {});
    if (res.success && res.path) {
      const input = document.getElementById('forensic-image-dir');
      if (input) input.value = res.path;
    } else if (!res.cancelled) {
      showToast(res.error || t('browse.failed'), 'warning');
    }
  } catch (e) { showToast(`${t('common.error')}: ${e.message}`, 'error'); }
}

function updateImageProgressUI(progress) {
  renderScanControlStatus(progress.status);
  const progressBar = document.getElementById('progress-bar');
  const progressMsg = document.getElementById('progress-message');
  const progressPct = document.getElementById('progress-percent');
  const total = Number(progress?.total || 0);
  const current = Number(progress?.current || 0);
  const pct = total > 0 ? Math.min(100, Math.round((current / total) * 100)) : 0;

  if (progressBar) progressBar.style.width = `${pct}%`;
  progressBar?.parentElement.setAttribute('aria-valuenow', String(pct));
  if (progressPct) progressPct.textContent = `${pct}%`;
  if (progressMsg) {
    progressMsg.textContent = progress.status === 'paused' ? t('scan.paused') : progress.status === 'stopping' ? t('scan.stopping') : total > 0
      ? t('image.progressWithBytes', { current: formatBytes(current), total: formatBytes(total) })
      : t('image.creating');
  }
}

async function waitForForensicImage(jobId) {
  while (true) {
    const res = await apiGet('/image/progress');
    if (!res.success) throw new Error(res.error || t('image.createError'));
    const progress = res.progress || {};
    if (jobId && progress.job_id && progress.job_id !== jobId) {
      await new Promise(resolve => setTimeout(resolve, 350));
      continue;
    }
    updateImageProgressUI(progress);
    if (!res.pending && (progress.status === 'completed' || progress.status === 'stopped')) return progress;
    if (progress.status === 'error') throw new Error(progress.message || t('image.createError'));
    await new Promise(resolve => setTimeout(resolve, 500));
  }
}

async function createForensicImageForScan(source) {
  const outputDir = document.getElementById('forensic-image-dir')?.value?.trim();
  if (!outputDir) throw new Error(t('image.outputRequired'));

  const resumable = pendingImage?.source === source && pendingImage.outputDir === outputDir;
  const imagePath = resumable ? pendingImage.path : buildForensicImagePath(source, outputDir);
  const startResponse = await apiPost('/image/create', {
    source,
    image_path: imagePath,
  });
  if (!startResponse.success) throw new Error(startResponse.error || t('image.createError'));

  showToast(t('image.started'), 'info');
  activeImageJob = startResponse.job_id;
  let progress;
  try {
    progress = await waitForForensicImage(activeImageJob);
  } finally {
    activeImageJob = null;
  }
  if (progress.status === 'stopped') {
    pendingImage = progress.sha256 ? null : { source, outputDir, path: imagePath };
    return null;
  }
  pendingImage = null;
  const badBlocks = progress.bad_blocks || 0;
  showToast(badBlocks ? t('image.badBlocks', { count: badBlocks }) : t('image.completed'), badBlocks ? 'warning' : 'success');
  return {
    imagePath: progress.image_path || startResponse.image_path || imagePath,
    manifestPath: progress.manifest_path || startResponse.manifest_path || '',
    sha256: progress.sha256 || '',
  };
}

async function startScan() {
  const scanSource = document.getElementById('scan-source')?.value || 'drive';
  let target;
  if (scanSource === 'folder') {
    target = document.getElementById('scan-folder-path')?.value?.trim();
    if (!target) { showToast(t('scan.enterFolder'), 'warning'); return; }
  } else {
    target = document.getElementById('scan-drive')?.value;
    if (!target) { showToast(t('scan.selectDriveFirst'), 'warning'); return; }
  }
  const mode      = document.getElementById('scan-mode')?.value || 'quick';
  const fileTypes = getSelectedFileTypes();
  const includeRawFragments = document.getElementById('include-raw-fragments').checked;
  if (includeRawFragments && fileTypes) {
    showToast(t('raw.allTypes'), 'warning');
    return;
  }
  const originalTarget = target;
  const imageFirst = scanSource === 'drive' && isForensicImageFirstEnabled();

  try {
    await resetScanState();
    isScanning = true;
    disableScanControls();

    document.getElementById('scan-progress')?.classList.remove('hidden');
    if (imageFirst) {
      renderScanControlStatus('imaging');
      const progressMsg = document.getElementById('progress-message');
      const progressPct = document.getElementById('progress-percent');
      const progressBar = document.getElementById('progress-bar');
      if (progressMsg) progressMsg.textContent = t('image.creating');
      if (progressPct) progressPct.textContent = '0%';
      if (progressBar) progressBar.style.width = '0%';
      const imageResult = await createForensicImageForScan(originalTarget);
      if (!imageResult) {
        isScanning = false;
        clearLocalScanState();
        enableScanControls();
        showToast(t('image.stopped'), 'info');
        return;
      }
      target = imageResult.imagePath;
      const progressMsgAfterImage = document.getElementById('progress-message');
      const progressPctAfterImage = document.getElementById('progress-percent');
      const progressBarAfterImage = document.getElementById('progress-bar');
      if (progressMsgAfterImage) progressMsgAfterImage.textContent = t('scan.waiting');
      if (progressPctAfterImage) progressPctAfterImage.textContent = '0%';
      if (progressBarAfterImage) progressBarAfterImage.style.width = '0%';
    }

    const payload = { drive: target, mode, file_types: fileTypes, include_raw_fragments: includeRawFragments };

    const response = await apiPost('/scan/start', payload);
    if (response.success) {
      state.currentJob = response.job_id || null;
      state.currentScanMeta = {
        drive: target,
        originalDrive: originalTarget,
        forensicImageFirst: imageFirst,
        mode: response.effective_mode || mode,
        sourceKind: response.source_kind || scanSource,
        jobId: response.job_id || '',
        createdAt: '',
        scanContext: {
          source_kind: response.source_kind || scanSource,
          filesystem: response.filesystem || '',
          supports_deep_folder_scan: Boolean(response.supports_deep_folder_scan),
          requested_mode: response.requested_mode || mode,
          effective_mode: response.effective_mode || mode,
          strategy: response.scan_strategy || '',
          note_code: response.scan_note_code || '',
          path_selected: true,
        },
      };
      renderFolderScanLegend(state.currentScanMeta.scanContext);
      showToast(t('scan.started'), 'success');
      pollScanProgress(state.currentJob, activeScanViewToken);
    } else {
      throw new Error(response.error);
    }
  } catch (error) {
    isScanning = false;
    enableScanControls();
    showToast(t('scan.startError', { message: error.message }), 'error');
    document.getElementById('scan-progress')?.classList.add('hidden');
  }
}

function pollScanProgress(jobId = state.currentJob, viewToken = activeScanViewToken) {
  if (scanEventSource) { scanEventSource.close(); scanEventSource = null; }

  // Usando Server-Sent Events (SSE) ao invés de Polling (Resolvendo o bottleneck de requisições - ARCH-01)
  const streamSuffix = jobId ? `?job_id=${encodeURIComponent(jobId)}` : '';
  const source = new EventSource(`/api/scan/progress/stream${streamSuffix}`);
  scanEventSource = source;

  scanEventSource.onmessage = function(event) {
    try {
      const res = JSON.parse(event.data);
      if (res.success && scanEventSource === source) {
        if (viewToken !== activeScanViewToken) {
          return;
        }
        if (jobId && res.progress.job_id && res.progress.job_id !== jobId) {
          return;
        }
        updateScanUI(res.progress);
        updateDashboardScanBanner(res.progress);
        
        if (res.progress.status === 'paused') {
          source.close();
          scanEventSource = null;
        } else if (['completed', 'stopped'].includes(res.progress.status)) {
          if (scanEventSource) { scanEventSource.close(); scanEventSource = null; }
          isScanning = false;
          const stopped = res.progress.status === 'stopped';
          showToast(getLocalizedProgressMessage(res.progress), stopped ? 'info' : 'success');
          loadScanResults(jobId, viewToken);
          enableScanControls();
          hideScanBanner();
          // Troca Pausar/Parar por Nova Varredura / Limpar
          const pauseBtn = document.getElementById('pause-btn');
          const stopBtn  = document.getElementById('stop-btn');
          if (pauseBtn) {
            pauseBtn.dataset.paused = 'false';
            pauseBtn.onclick = prepareNewScan;
            pauseBtn.innerHTML = `<i class="fas fa-redo mr-1"></i>${t('scan.newScan')}`;
            pauseBtn.className = 'px-4 py-2 bg-primary/20 hover:bg-primary/30 text-primary rounded-lg text-sm font-medium transition';
          }
          if (stopBtn)  {
            stopBtn.onclick  = () => { resetScanState({ clearServer: true }); };
            stopBtn.innerHTML  = `<i class="fas fa-trash mr-1"></i>${t('scan.clear')}`;
            stopBtn.className  = 'px-4 py-2 bg-gray-700 hover:bg-gray-600 text-gray-300 rounded-lg text-sm font-medium transition';
          }
        } else if (res.progress.status === 'error') {
          if (scanEventSource) { scanEventSource.close(); scanEventSource = null; }
          isScanning = false;
          showToast(t('scan.failed'), 'error');
          enableScanControls();
          hideScanBanner();
        }
      }
    } catch (err) {
      console.error('Erro ao decodificar SSE:', err);
    }
  };

  scanEventSource.onerror = function(err) {
    console.warn('Conexão SSE de progresso encerrada ou interrompida', err);
    if (scanEventSource === source && source.readyState === EventSource.CLOSED) {
      scanEventSource.close();
      scanEventSource = null;
    }
  };
}

function updateDashboardScanBanner(progress) {
  const banner = document.getElementById('dashboard-scan-banner');
  const navBadges = document.querySelectorAll('[data-scan-indicator]');
  if (!banner) return;
  const active = ['scanning', 'paused', 'stopping'].includes(progress.status);
  if (active) {
    banner.classList.remove('hidden');
    const isPaused = progress.status === 'paused';
    const labelKey = progress.status === 'stopping' ? 'scan.stopping' : isPaused ? 'nav.paused' : 'nav.scanning';

    navBadges.forEach(navBadge => {
      const label = navBadge.querySelector('[data-scan-indicator-label]');
      const icon = navBadge.querySelector('[data-scan-indicator-icon]');
      navBadge.classList.add('is-visible');
      navBadge.classList.remove('hidden', 'bg-primary/15', 'text-primary', 'border-primary/30', 'bg-warning/20', 'text-warning', 'border-warning/30');
      if (isPaused) {
        navBadge.classList.add('bg-warning/20', 'text-warning', 'border-warning/30');
        if (icon) icon.className = 'fas fa-pause-circle text-xs';
      } else {
        navBadge.classList.add('bg-primary/15', 'text-primary', 'border-primary/30');
        if (icon) icon.className = 'fas fa-spinner fa-spin text-xs';
      }
      if (label) label.textContent = t(labelKey);
      navBadge.setAttribute('aria-label', t(labelKey));
    });

    banner.classList.remove('bg-primary/10', 'border-primary/30', 'bg-warning/10', 'border-warning/30');
    banner.classList.add(isPaused ? 'bg-warning/10' : 'bg-primary/10', isPaused ? 'border-warning/30' : 'border-primary/30');

    const titleEl = document.getElementById('dashboard-scan-title');
    if (titleEl) {
      titleEl.textContent = progress.status === 'stopping' ? t('scan.stopping') : isPaused ? t('dashboard.scanPaused') : t('dashboard.scanRunning');
      titleEl.className = isPaused ? 'font-semibold text-warning' : 'font-semibold text-primary';
    }

    const iconContainer = document.getElementById('dashboard-scan-icon-container');
    const iconEl = document.getElementById('dashboard-scan-icon');
    if (iconContainer && iconEl) {
      if (isPaused) {
        iconContainer.className = 'w-10 h-10 bg-warning/20 rounded-full flex items-center justify-center text-warning shadow-lg shadow-warning/10';
        iconEl.className = 'fas fa-pause text-warning text-lg';
      } else {
        iconContainer.className = 'w-10 h-10 bg-primary/20 rounded-full flex items-center justify-center text-primary shadow-lg shadow-primary/10 animate-pulse';
        iconEl.className = 'fas fa-spinner text-primary text-lg fa-spin';
      }
    }

    const pct = progress.total > 0 ? Math.max(0, Math.min(100, Math.round((progress.current / progress.total) * 100))) : 0;
    const clean = getLocalizedProgressMessage(progress);
    const msgEl = document.getElementById('dashboard-scan-msg');
    const pctEl = document.getElementById('dashboard-scan-pct');
    const btnEl = document.getElementById('dashboard-scan-btn');

    if (msgEl) msgEl.textContent = clean;
    if (pctEl) {
      pctEl.textContent = pct + '%';
      pctEl.className = isPaused ? 'text-2xl font-bold text-warning' : 'text-2xl font-bold text-primary';
    }
    
    if (btnEl) {
      btnEl.className = isPaused 
        ? 'px-4 py-2 bg-warning/20 hover:bg-warning/30 text-warning rounded-lg text-sm transition font-medium'
        : 'px-4 py-2 bg-primary/20 hover:bg-primary/30 text-primary rounded-lg text-sm transition font-medium';
    }
  } else {
    hideScanBanner();
  }
}

function hideScanBanner() {
  const banner = document.getElementById('dashboard-scan-banner');
  const navBadges = document.querySelectorAll('[data-scan-indicator]');
  if (banner) { banner.classList.add('hidden'); }
  navBadges.forEach(navBadge => {
    navBadge.classList.add('hidden');
    navBadge.classList.remove('is-visible', 'bg-primary/15', 'text-primary', 'border-primary/30', 'bg-warning/20', 'text-warning', 'border-warning/30');
  });
}

async function stopScan() {
  const button = document.getElementById('stop-btn');
  button.disabled = true;
  try {
    if (activeImageJob) {
      const response = await apiPost('/image/stop', { job_id: activeImageJob });
      if (!response.success) throw new Error(response.error);
      if (activeImageJob) renderScanControlStatus('stopping');
      return;
    }
    const { progress } = await apiPost('/scan/stop');
    if (!isScanning) return;
    updateScanUI(progress);
    updateDashboardScanBanner(progress);
    pollScanProgress();
  } catch (error) {
    button.disabled = scanControlStatus === 'stopping';
    showToast(t('scan.stopError', { message: error.message }), 'error');
  }
}

async function pauseScan() {
  const btn = document.getElementById('pause-btn');
  const isPaused = btn?.dataset.paused === 'true';
  btn.disabled = true;
  try {
    const action = isPaused ? 'resume' : 'pause';
    if (activeImageJob) {
      const response = await apiPost('/image/' + action, { job_id: activeImageJob });
      if (!response.success) throw new Error(response.error);
      if (activeImageJob && scanControlStatus !== 'stopping') renderScanControlStatus(isPaused ? 'imaging' : 'paused');
      return;
    }
    const { progress } = await apiPost('/scan/' + action);
    if (!isScanning || scanControlStatus === 'stopping') return;
    updateScanUI(progress);
    updateDashboardScanBanner(progress);
    if (isPaused) {
      showToast(t('scan.resumed'), 'success');
      pollScanProgress();
    } else {
      showToast(t('scan.pausedToast'), 'info');
      if (scanEventSource) { scanEventSource.close(); scanEventSource = null; }
    }
  } catch (error) {
    showToast(t('scan.pauseError', { message: error.message }), 'error');
  } finally {
    btn.disabled = scanControlStatus === 'stopping';
  }
}

let lastScanProgress = null;
let scanControlStatus = 'scanning';

function renderScanControlStatus(status) {
  scanControlStatus = status;
  const paused = status === 'paused';
  const stopping = status === 'stopping';
  const start = document.getElementById('start-scan-btn');
  const pause = document.getElementById('pause-btn');
  const stop = document.getElementById('stop-btn');
  const icon = paused ? 'fa-pause' : 'fa-spinner fa-spin';
  const label = paused ? 'scan.paused' : stopping ? 'scan.stopping' : status === 'imaging' ? 'image.creating' : 'nav.scanning';
  start.dataset.scanStatus = status;
  document.getElementById('scan-progress').dataset.scanStatus = status;
  start.innerHTML = `<i class="fas ${icon} mr-2" aria-hidden="true"></i>${t(label)}`;
  pause.dataset.paused = String(paused);
  pause.innerHTML = `<i class="fas ${paused ? 'fa-play' : 'fa-pause'} mr-1" aria-hidden="true"></i>${t(paused ? 'recovery.resume' : 'recovery.pause')}`;
  pause.disabled = stopping;
  stop.disabled = stopping;
}

function updateScanUI(progress) {
  lastScanProgress = progress;
  document.getElementById('scan-progress').dataset.scanStatus = progress.status;
  if (progress.status !== scanControlStatus && ['scanning', 'paused', 'stopping'].includes(progress.status)) {
    renderScanControlStatus(progress.status);
  }
  const bar = document.getElementById('progress-bar');
  const message = document.getElementById('progress-message');
  const percent = document.getElementById('progress-percent');
  if (bar && message && percent) {
    let pct = 0;
    if (progress.status === 'completed') {
      pct = 100;
    } else {
      pct = progress.total > 0 ? Math.max(0, Math.min(100, Math.round((progress.current / progress.total) * 100))) : 0;
    }
    bar.style.width = `${pct}%`;
    bar.parentElement.setAttribute('aria-valuenow', String(pct));
    percent.textContent = `${pct}%`;
    const clean = getLocalizedProgressMessage(progress);
    message.textContent = clean;
  }

  const counts = progress.file_counts || {};
  // Enriquece file_counts com dados dos resultados actuais se os contadores forem zero
  if (state.scanResults && state.scanResults.length > 0 && Object.values(counts).every(v => v === 0)) {
    state.scanResults.forEach(r => {
      const category = r.category || getCategoryByExtension(r.extension);
      if (category !== 'other') counts[category] = (counts[category] || 0) + 1;
    });
  }
  if (counts && Object.keys(counts).length > 0) {
    let countsEl = document.getElementById('scan-live-counts');
    if (!countsEl) {
      const progSection = document.getElementById('scan-progress');
      if (progSection) {
        countsEl = document.createElement('div');
        countsEl.id = 'scan-live-counts';
        countsEl.className = 'mt-4 scan-counter-grid';
        progSection.appendChild(countsEl);
      }
    }
    if (countsEl) {
      const cats = [
        { key:'image',    label:t('category.images'),    icon:'fa-image',       color:'text-blue-400' },
        { key:'video',    label:t('category.videos'),    icon:'fa-video',       color:'text-purple-400' },
        { key:'audio',    label:t('category.audio'),     icon:'fa-music',       color:'text-green-400' },
        { key:'document', label:t('category.documents'), icon:'fa-file-alt',    color:'text-yellow-400' },
        { key:'archive',  label:t('category.archives'),  icon:'fa-file-zipper', color:'text-orange-400' },
      ];
      countsEl.innerHTML = cats.map(c => `
        <div class="bg-gray-800/60 rounded-lg px-3 py-2 flex items-center gap-2">
          <i class="fas ${c.icon} ${c.color} text-xs"></i>
          <div>
            <div class="text-xs text-gray-400">${c.label}</div>
            <div class="text-sm font-bold">${counts[c.key] ?? 0}</div>
          </div>
        </div>
      `).join('');
    }
  }
}

async function loadScanResults(jobId = state.currentJob, viewToken = activeScanViewToken) {
  try {
    const suffix = jobId ? `?job_id=${encodeURIComponent(jobId)}&_=${Date.now()}` : `?_=${Date.now()}`;
    const response = await apiGet(`/scan/results${suffix}`);
    if (response.success) {
      if (viewToken !== activeScanViewToken) {
        return;
      }
      if (response.pending) return;
      if (jobId && response.job_id && response.job_id !== jobId) {
        return;
      }
      if (state.currentJob && jobId && state.currentJob !== jobId) {
        return;
      }
      state.scanResults = response.results;
      state.currentJob = response.job_id || jobId || null;
      state.currentScanMeta = {
        drive: response.drive || '',
        mode: response.mode || '',
        sourceKind: response.source_kind || '',
        scanContext: {
          ...(response.scan_context || {}),
          path_selected: Boolean(response.drive),
        },
        jobId: response.job_id || jobId || '',
        createdAt: response.created_at || '',
        partial: response.status === 'cancelled',
        readable: response.session_readable !== false,
      };
      document.querySelector('.result-destination').classList.toggle('hidden', !state.currentScanMeta.readable);
      displayScanResults();
      document.getElementById('scan-results')?.classList.remove('hidden');
      renderFolderScanLegend(state.currentScanMeta.scanContext);
    }
  } catch (error) { showToast(`${t('common.error')}: ${error.message}`, 'error'); }
}

let currentSelectionFilter = 'all';
let currentSelectionSort = 'confidence_desc';
let resultState = 'all';
const resultStates = {
  deleted: ['fa-trash-can', 'tone-warning'],
  active: ['fa-file-circle-check', 'tone-success'],
  unknown: ['fa-circle-question', ''],
  other: ['fa-puzzle-piece', ''],
};

function getResultState(result) {
  return Object.hasOwn(resultStates, result.file_state) ? result.file_state : 'unknown';
}

document.querySelectorAll('[data-result-state]').forEach(button => {
  button.onclick = () => {
    resultState = button.dataset.resultState;
    goToPage(1);
  };
});

// Paginação local
let currentPage = 1;
const pageSizeControl = document.getElementById('results-page-size');
let itemsPerPage = Number(pageSizeControl.value);
pageSizeControl.addEventListener('change', () => {
  const firstVisible = (currentPage - 1) * itemsPerPage;
  itemsPerPage = Number(pageSizeControl.value);
  goToPage(Math.floor(firstVisible / itemsPerPage) + 1);
});
let resultSearchTimer;
document.getElementById('result-search-filters').addEventListener('input', () => {
  clearTimeout(resultSearchTimer);
  resultSearchTimer = setTimeout(() => goToPage(1), 120);
});

function applySelectionFilter(cat) {
  currentSelectionFilter = cat;
  currentPage = 1; // Reseta página
  closeResultsMenu();
  displayScanResults();
}

function applySelectionSort(sortType) {
  currentSelectionSort = sortType;
  currentPage = 1; // Reseta página
  closeResultsMenu();
  displayScanResults();
}

function goToPage(page) {
  currentPage = page;
  displayScanResults();
}

function displayScanResults() {
  const tbody = document.getElementById('results-table-body');
  const resultsMeta = document.getElementById('scan-results-meta');
  if (!tbody) return;
  tbody.innerHTML = '';
  const stateCounts = { all: state.scanResults.length, deleted: 0, active: 0, unknown: 0, other: 0 };
  state.scanResults.forEach(result => stateCounts[getResultState(result)]++);
  document.querySelectorAll('[data-result-state]').forEach(button => {
    const value = button.dataset.resultState;
    button.setAttribute('aria-pressed', String(value === resultState));
    button.querySelector('[data-state-total]').textContent = stateCounts[value].toLocaleString(currentLang);
  });

  if (resultsMeta && state.currentScanMeta?.jobId) {
    const startedAt = state.currentScanMeta.createdAt
      ? new Date(state.currentScanMeta.createdAt).toLocaleString(currentLang)
      : '';
    const filesystem = state.currentScanMeta.scanContext?.filesystem || '';
    const sourceLabel = state.currentScanMeta.sourceKind === 'folder'
      ? t('recovery.sourceFolder')
      : state.currentScanMeta.sourceKind === 'drive'
        ? t('recovery.sourceDrive')
        : '';
    const modeLabel = state.currentScanMeta.mode === 'deep'
      ? t('recovery.deep')
      : state.currentScanMeta.mode === 'quick'
        ? t('recovery.quick')
        : state.currentScanMeta.mode;
    const rawStatus = state.currentScanMeta.scanContext?.raw_fragments_status;
    const rawNote = ['unavailable', 'limited', 'incomplete'].includes(rawStatus) ? t(`raw.${rawStatus}`) : '';
    const partial = state.currentScanMeta.partial ? t('scan.partialLabel') : '';
    const evidence = state.currentScanMeta.readable === false ? t('sessions.evidence') : '';
    const metaParts = [partial, evidence, sourceLabel, filesystem, modeLabel, state.currentScanMeta.drive, startedAt, rawNote].filter(Boolean);
    resultsMeta.textContent = metaParts.join(' • ');
    resultsMeta.classList.remove('hidden');
  }
  
  if (!state.scanResults || state.scanResults.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" class="px-4 py-8 text-center text-gray-500">${t('scan.noFiles')}</td></tr>`;
    updatePageCheckbox([]);
    updateRecoverButton();
    renderPager('results-pager', 1, 0, itemsPerPage, goToPage);
    return;
  }

  const filtered = getFilteredResultsWithIndex();

  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td colspan="7" class="px-4 py-8 text-center text-gray-500">${t('scan.noFilterMatch')}</td></tr>`;
    updatePageCheckbox([]);
    updateRecoverButton();
    renderPager('results-pager', 1, 0, itemsPerPage, goToPage);
    return;
  }

  const totalItems = filtered.length;
  const totalPages = Math.ceil(totalItems / itemsPerPage);
  
  if (currentPage > totalPages) currentPage = totalPages;
  if (currentPage < 1) currentPage = 1;

  const startIndex = (currentPage - 1) * itemsPerPage;
  const paginatedItems = filtered.slice(startIndex, startIndex + itemsPerPage);

  paginatedItems.forEach(result => {
    const row = document.createElement('tr');
    row.className = 'hover:bg-gray-800/50 transition';
    const fragmentLabel = result.fragment_kind === 'text' ? t('raw.text') : t('raw.binary');
    const filename = result.fragment_kind ? fragmentLabel : (result.filename || result.extension.toUpperCase());
    const category = result.category || getCategoryByExtension(result.extension);
    const categoryLabel = result.heuristic_reconstruction ? t('recovery.heuristicReconstruction')
      : result.fragment_kind ? t('raw.labelShort') : translateCategory(category);
    const detectionLabel = /^(filesystem:|ntfs:|fat32:|exfat:|ext4:)/.test(result.signature_matched || '')
      ? t('catalog.metadata') : result.signature_matched === 'pronom:fixed-header' ? t('catalog.identification') : '';
    const modified = result.modified_at ? new Date(result.modified_at) : null;
    const date = modified && Number.isFinite(modified.getTime()) ? modified.toLocaleString(currentLang) : '';
    const dateSource = ['ntfs', 'folder'].includes(result.modified_source) ? t(`results.date.${result.modified_source}`) : '';
    const sourceDetails = [result.original_path || t('results.pathUnknown'),
      date ? [date, dateSource].filter(Boolean).join(' · ') : t('results.dateUnknown')];
    const confColor = result.confidence >= 0.8 ? 'text-success' : result.confidence >= 0.5 ? 'text-warning' : 'text-danger';
    const statusIcon = result.confidence >= 0.8 ? '<i class="fas fa-check-circle text-success"></i>'
      : result.confidence >= 0.5 ? '<i class="fas fa-exclamation-circle text-warning"></i>'
      : '<i class="fas fa-times-circle text-danger"></i>';
    const facts = [];
    const fileState = getResultState(result);
    const [stateIcon, stateTone] = resultStates[fileState];
    if (result.filesystem) facts.push(t('confidence.metadata', { filesystem: result.filesystem }));
    if (['valid', 'partial', 'corrupt'].includes(result.validation_status)) {
      facts.push(t(`confidence.${result.validation_status}`));
    }
    if (result.is_fragmented) facts.push(t('confidence.fragmented'));
    if (result.allocated_evidence < 0) facts.push(t('confidence.allocated'));
    if (!facts.length) facts.push(t('confidence.estimated'));
      
    const isChecked = state.selectedFiles.has(result.originalIndex);
    
    row.innerHTML = `
      <td class="px-4 py-3"><input type="checkbox" class="file-checkbox rounded bg-gray-700 border-gray-600" data-index="${result.originalIndex}" onchange="toggleSingleFile(this, ${result.originalIndex})" ${isChecked ? 'checked' : ''}></td>
      <td class="px-4 py-3">
        <div class="flex items-center">
          <i class="fas ${getFileIcon(result.extension, category)} text-gray-400 mr-2 text-lg w-5 text-center"></i>
          <div>
            <div class="font-medium result-filename">${escapeHtml(filename)}</div>
            <div class="text-xs text-gray-500">${escapeHtml(categoryLabel)}${detectionLabel ? ` · ${detectionLabel}` : ''}</div>
            <div class="result-source-details" dir="auto">${escapeHtml(sourceDetails.join(' · '))}</div>
          </div>
        </div>
      </td>
      <td class="px-4 py-3"><span class="status-pill file-state ${stateTone}"><i class="fas ${stateIcon}" aria-hidden="true"></i>${t(`results.${fileState}`)}</span></td>
      <td class="px-4 py-3 text-sm">${formatBytes(result.size)}</td>
      <td class="px-4 py-3">
        <details class="confidence-details">
          <summary class="${confColor}">
            <span aria-hidden="true">${statusIcon}</span>
            <span>${(result.confidence * 100).toFixed(0)}%</span>
            <i class="fas fa-chevron-down" aria-hidden="true"></i>
            <span class="sr-only">${t('confidence.explain')}</span>
          </summary>
          <ul>${facts.map(fact => `<li>${escapeHtml(fact)}</li>`).join('')}</ul>
        </details>
      </td>
      <td class="px-4 py-3 text-sm text-gray-400 font-mono text-xs">0x${result.offset.toString(16).toUpperCase()}</td>
      <td class="px-4 py-3">
        <div class="result-row-actions">
          <button type="button" data-preview-index="${result.originalIndex}" class="control-button">
            <i class="fas fa-eye" aria-hidden="true"></i>
          </button>
          <button type="button" data-recover-row class="control-button" title="${t('table.recover')}">
            <i class="fas fa-download" aria-hidden="true"></i>
          </button>
        </div>
      </td>
    `;
    row.querySelector('.file-checkbox').setAttribute('aria-label', t('recovery.selectFile', { filename }));
    const previewButton = row.querySelector('[data-preview-index]');
    previewButton.title = t('preview.title');
    previewButton.setAttribute('aria-label', t('preview.open', { filename }));
    previewButton.onclick = () => openFilePreview(result.originalIndex);
    const recoverButton = row.querySelector('[data-recover-row]');
    recoverButton.disabled = state.currentScanMeta?.readable === false;
    recoverButton.setAttribute('aria-label', t('recovery.recoverFile', { filename }));
    recoverButton.onclick = () => recoverSelected([result.originalIndex]);
    tbody.appendChild(row);
  });

  // Checkbox de select-all baseia-se nos itens VISÍVEIS (da página atual)
  updatePageCheckbox(paginatedItems);
  
  updateRecoverButton();
  renderPager('results-pager', currentPage, totalItems, itemsPerPage, goToPage);
}

function renderPager(id, page, total, pageSize, navigate) {
  const pager = document.getElementById(id);
  pager.hidden = total === 0;
  if (!total) return;

  const pages = Math.ceil(total / pageSize);
  const controls = pager.querySelector('.pagination-controls');
  controls.hidden = pages <= 1;
  const format = new Intl.NumberFormat(currentLang);
  pager.querySelector('[data-page-range]').textContent = t('pagination.range', {
    start: format.format((page - 1) * pageSize + 1),
    end: format.format(Math.min(page * pageSize, total)),
    total: format.format(total),
  });
  pager.querySelector('[data-page-current]').textContent = t('pagination.position', {
    page: format.format(page), total: format.format(pages),
  });
  const [previous, next] = controls.querySelectorAll('[data-page-step]');
  previous.disabled = page <= 1;
  next.disabled = page >= pages;
  previous.onclick = () => navigate(page - 1);
  next.onclick = () => navigate(page + 1);

  const numbers = controls.querySelector('[data-page-numbers]');
  const restoreFocus = numbers.contains(document.activeElement);
  const visible = [...new Set([1, page - 1, page, page + 1, pages])]
    .filter(number => number >= 1 && number <= pages).sort((a, b) => a - b);
  const labels = visible.flatMap((number, index) => [
    number > visible[index - 1] + 1 ? '<span aria-hidden="true">…</span>' : '',
    `<button type="button" data-page="${number}" ${number === page ? 'aria-current="page"' : ''}
      aria-label="${t('pagination.page', { page: format.format(number) })}">${format.format(number)}</button>`,
  ]);
  numbers.innerHTML = labels.join('');
  numbers.querySelectorAll('button').forEach(button => {
    button.onclick = () => navigate(Number(button.dataset.page));
  });
  if (restoreFocus && !controls.hidden) numbers.querySelector('[aria-current="page"]').focus({ preventScroll: true });
}

const filePreview = document.getElementById('file-preview');
const previewContent = document.getElementById('file-preview-content');
const previewStatus = document.getElementById('file-preview-status');
let previewItems = [];
let previewPosition = 0;
let previewRequest = 0;

function openFilePreview(index) {
  previewItems = getFilteredResultsWithIndex();
  const position = previewItems.findIndex(item => item.originalIndex === index);
  if (position < 0 || !state.currentJob) return;
  filePreview.showModal();
  showFilePreview(position);
}

async function showFilePreview(position) {
  const result = previewItems[position];
  if (!result) return;
  previewPosition = position;
  const request = ++previewRequest;
  const job = state.currentJob;
  const name = result.filename || result.extension.toUpperCase();
  const validation = ['valid', 'partial', 'corrupt'].includes(result.validation_status)
    ? t(`confidence.${result.validation_status}`) : '';
  document.getElementById('file-preview-name').textContent = name;
  document.getElementById('file-preview-meta').textContent = [
    translateCategory(result.category || getCategoryByExtension(result.extension)),
    `.${result.extension}`, formatBytes(result.size),
    t('preview.confidence', { percent: Math.round(result.confidence * 100) }),
    result.filesystem, validation,
  ].filter(Boolean).join(' · ');
  document.getElementById('file-preview-position').textContent = t('preview.position', { position: position + 1, total: previewItems.length });
  document.getElementById('file-preview-previous').disabled = position <= 0;
  document.getElementById('file-preview-next').disabled = position >= previewItems.length - 1;
  document.getElementById('file-preview-selected').checked = state.selectedFiles.has(result.originalIndex);
  document.getElementById('file-preview-recover').disabled = state.currentScanMeta?.readable === false;
  previewContent.replaceChildren();
  previewContent.scrollTop = 0;
  previewStatus.textContent = t('preview.loading');
  previewContent.setAttribute('aria-busy', 'true');
  try {
    const { preview } = await apiPost('/scan/preview', { job_id: job, index: result.originalIndex });
    if (request !== previewRequest || !filePreview.open || job !== state.currentJob) return;
    renderFilePreview(preview);
  } catch (error) {
    if (request === previewRequest && filePreview.open) previewStatus.textContent = error.message;
  } finally {
    if (request === previewRequest) previewContent.setAttribute('aria-busy', 'false');
  }
}

function renderFilePreview(preview) {
  if (preview.kind === 'image') {
    const image = document.createElement('img');
    image.src = `data:image/png;base64,${preview.png_base64}`;
    image.alt = t('preview.thumbnail');
    previewContent.append(image);
    previewStatus.textContent = t('preview.dimensions', { width: preview.width, height: preview.height });
  } else if (preview.kind === 'text') {
    const text = document.createElement('pre');
    text.dir = 'auto';
    text.textContent = preview.text;
    previewContent.append(text);
    previewStatus.textContent = t(preview.truncated ? 'preview.excerpt' : 'preview.text');
  } else if (preview.kind === 'archive') {
    const entries = document.createElement('ul');
    for (const entry of preview.entries) {
      const row = document.createElement('li');
      const name = document.createElement('bdi');
      const size = document.createElement('span');
      name.textContent = entry.name;
      size.textContent = formatBytes(entry.size);
      row.append(name, size);
      entries.append(row);
    }
    previewContent.append(entries);
    previewStatus.textContent = t('preview.entries', { shown: preview.entries.length, total: preview.total });
  } else {
    const message = document.createElement('p');
    message.className = 'file-preview-empty';
    message.textContent = t(`preview.${preview.reason}`);
    previewContent.append(message);
    previewStatus.textContent = '';
    if (preview.reason === 'sessionUnavailable') document.getElementById('file-preview-recover').disabled = true;
  }
}

document.getElementById('file-preview-previous').onclick = () => showFilePreview(previewPosition - 1);
document.getElementById('file-preview-next').onclick = () => showFilePreview(previewPosition + 1);
document.getElementById('file-preview-selected').onchange = event => {
  const index = previewItems[previewPosition].originalIndex;
  const visible = document.querySelector(`.file-checkbox[data-index="${index}"]`);
  if (visible) visible.checked = event.target.checked;
  toggleSingleFile(event.target, index);
};
document.getElementById('file-preview-recover').onclick = () => {
  const index = previewItems[previewPosition].originalIndex;
  filePreview.close();
  recoverSelected([index]);
};
filePreview.addEventListener('close', () => {
  previewRequest++;
  previewItems = [];
  previewContent.replaceChildren();
});

function formatBytes(bytes, decimals = 2) {
  if (bytes === 0) return '0 Bytes';
  const k = 1024;
  const dm = decimals < 0 ? 0 : decimals;
  const sizes = ['Bytes', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(dm)) + ' ' + sizes[i];
}

function getFileIcon(ext, category) {
  return {'jpg':'fa-image','jpeg':'fa-image','png':'fa-image','gif':'fa-image',
          'mp4':'fa-video','avi':'fa-video','mkv':'fa-video',
          'pdf':'fa-file-pdf','doc':'fa-file-word','docx':'fa-file-word',
          'xls':'fa-file-excel','xlsx':'fa-file-excel',
          'mp3':'fa-music','wav':'fa-music',
          'zip':'fa-file-zipper','rar':'fa-file-zipper'}[ext] || FILE_CATEGORIES[category]?.[1] || 'fa-file';
}

function selectAllFiles() {
  toggleAllFilteredFiles();
}

function getFilteredResultsWithIndex() {
  const normalize = value => String(value || '').normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
  const query = normalize(document.getElementById('result-query').value).trim().split(/\s+/).filter(Boolean);
  const discovery = document.getElementById('result-discovery').value;
  const minSize = document.getElementById('result-min').valueAsNumber * 1024;
  const maxSize = document.getElementById('result-max').valueAsNumber * 1024;
  const filtered = state.scanResults.filter(result => {
    if (currentSelectionFilter !== 'all' && (result.category || getCategoryByExtension(result.extension)) !== currentSelectionFilter) return false;
    if (resultState !== 'all' && getResultState(result) !== resultState) return false;
    const method = /^(filesystem:|ntfs:|fat32:|exfat:|ext4:)/.test(result.signature_matched) ? 'metadata' : 'carving';
    if (discovery !== 'all' && method !== discovery) return false;
    if (result.size < minSize || result.size > maxSize) return false;
    if (!query.length) return true;
    const haystack = normalize([result.filename, `.${result.extension}`, result.original_path].join(' '));
    return query.every(term => haystack.includes(term));
  }).map(result => ({ ...result, originalIndex: result.index }));
  filtered.sort((a, b) => {
    if (currentSelectionSort === 'confidence_desc') {
      return b.confidence - a.confidence || b.size - a.size;
    } else if (currentSelectionSort === 'size_desc') {
      return b.size - a.size;
    } else if (currentSelectionSort === 'size_asc') {
      return a.size - b.size;
    }
    return 0;
  });
  return filtered;
}

function getPaginatedResults() {
  const filtered = getFilteredResultsWithIndex();
  const startIndex = (currentPage - 1) * itemsPerPage;
  return filtered.slice(startIndex, startIndex + itemsPerPage);
}

function setPageSelection(checked) {
  getPaginatedResults().forEach(result => {
    if (checked) state.selectedFiles.add(result.originalIndex);
    else state.selectedFiles.delete(result.originalIndex);
  });
  displayScanResults();
}

function togglePageSelection() {
  const pageItems = getPaginatedResults();
  const allChecked = pageItems.length > 0 && pageItems.every(item => state.selectedFiles.has(item.originalIndex));
  setPageSelection(!allChecked);
}

function toggleAllFilteredFiles() {
  const filteredItems = getFilteredResultsWithIndex();
  const allChecked = filteredItems.length > 0
    && filteredItems.every(item => state.selectedFiles.has(item.originalIndex));
  filteredItems.forEach(item => {
    if (allChecked) state.selectedFiles.delete(item.originalIndex);
    else state.selectedFiles.add(item.originalIndex);
  });
  displayScanResults();
}

function toggleSingleFile(checkbox, idx) {
  checkbox.checked ? state.selectedFiles.add(idx) : state.selectedFiles.delete(idx);
  updateRecoverButton();
  updatePageCheckbox(getPaginatedResults());
}

function updatePageCheckbox(items) {
  const checkbox = document.getElementById('select-all');
  const selected = items.filter(item => state.selectedFiles.has(item.originalIndex)).length;
  checkbox.disabled = !items.length;
  checkbox.checked = selected > 0 && selected === items.length;
  checkbox.indeterminate = selected > 0 && selected < items.length;
}

function updateRecoverButton() {
  const canExportAlternatives = state.scanResults.some(
    item => item.alternative_count > 0 && state.selectedFiles.has(item.index),
  );
  document.getElementById('recovery-alternatives-option').classList.toggle('hidden', !canExportAlternatives);
  document.getElementById('recovery-export-alternatives').disabled = !canExportAlternatives;
  const btn = document.getElementById('btn-recover');
  if (btn) {
    if (state.selectedFiles.size > 0 && state.currentScanMeta?.readable !== false) {
      btn.innerHTML = `<i class="fas fa-download mr-2" aria-hidden="true"></i>${t('recovery.recoverSelected')} (${state.selectedFiles.size})`;
      btn.disabled = false;
      btn.classList.remove('opacity-50', 'cursor-not-allowed');
    } else {
      btn.innerHTML = `<i class="fas fa-download mr-2" aria-hidden="true"></i>${t('recovery.recoverSelected')}`;
      btn.disabled = true;
      btn.classList.add('opacity-50', 'cursor-not-allowed');
    }
  }

  const pageButton = document.getElementById('btn-select-page');
  if (pageButton) {
    const pageItems = getPaginatedResults();
    const pageSelected = pageItems.length > 0 && pageItems.every(item => state.selectedFiles.has(item.originalIndex));
    pageButton.querySelector('span').textContent = pageSelected ? t('recovery.clearPage') : t('recovery.selectPage');
    pageButton.disabled = !pageItems.length;
  }

  const allButton = document.getElementById('btn-select-all-results');
  if (allButton) {
    const filteredItems = getFilteredResultsWithIndex();
    const allSelected = filteredItems.length > 0
      && filteredItems.every(item => state.selectedFiles.has(item.originalIndex));
    const count = filteredItems.length;
    allButton.querySelector('span').textContent = t(allSelected ? 'results.clearFiltered' : 'results.selectFiltered', { count });
    allButton.disabled = !filteredItems.length;
    const visible = filteredItems.filter(item => state.selectedFiles.has(item.originalIndex)).length;
    document.getElementById('result-selection-scope').textContent = state.selectedFiles.size
      ? t('results.selectionScope', { selected: state.selectedFiles.size, visible }) : '';
  }
}

const sessionFile = document.getElementById('session-file');
const sessionList = document.getElementById('session-list');
let sessionPage = 1;
let sessionRequest = 0;

async function loadSessions(page = 1) {
  const requestId = ++sessionRequest;
  const status = document.getElementById('session-list-status');
  sessionList.setAttribute('aria-busy', 'true');
  status.textContent = t('sessions.loading');
  try {
    const response = await apiGet(`/sessions?page=${page}`);
    if (requestId !== sessionRequest) return;
    sessionPage = response.page;
    sessionList.replaceChildren(...response.sessions.map(renderSavedSession));
    renderPager('sessions-pager', sessionPage, response.total, response.page_size, loadSessions);
    status.textContent = response.sessions.length ? '' : t('sessions.empty');
  } catch (error) {
    if (requestId === sessionRequest) status.textContent = error.message;
  } finally {
    if (requestId === sessionRequest) sessionList.setAttribute('aria-busy', 'false');
  }
}

function renderSavedSession(session) {
  const row = document.createElement('li');
  const date = session.created_at ? new Date(session.created_at) : null;
  const details = [
    date && Number.isFinite(date.getTime()) ? date.toLocaleString(currentLang) : session.id,
    session.unavailable ? t('sessions.invalid') : session.status === 'cancelled' ? t('scan.partialLabel') : t('sessions.completed'),
    session.mode === 'deep' ? t('recovery.deep') : session.mode === 'quick' ? t('recovery.quick') : '',
    Number.isInteger(session.row_count) ? t('sessions.files', { count: session.row_count }) : '',
    session.review_only ? t('sessions.evidence') : '',
  ].filter(Boolean);
  row.className = 'session-row';
  row.innerHTML = `
    <div class="session-description">
      <i class="fas fa-file-lines" aria-hidden="true"></i>
      <div><h3 dir="auto">${escapeHtml(session.source || session.id)}</h3><p>${escapeHtml(details.join(' · '))}</p></div>
    </div>
    <div class="session-row-actions">
      <button type="button" class="control-button" data-session-action="open" ${session.unavailable ? 'disabled' : ''}><i class="fas fa-folder-open" aria-hidden="true"></i><span>${t('sessions.open')}</span></button>
      <button type="button" class="control-button" data-session-action="export" ${session.unavailable ? 'disabled' : ''}><i class="fas fa-file-export" aria-hidden="true"></i><span>${t('sessions.export')}</span></button>
      <button type="button" class="control-button session-delete" data-session-action="delete"><i class="fas fa-trash-can" aria-hidden="true"></i><span>${t('sessions.delete')}</span></button>
    </div>`;
  row.querySelectorAll('[data-session-action]').forEach(button => {
    button.onclick = () => runSessionAction(session, button);
  });
  return row;
}

async function runSessionAction(session, button) {
  const action = button.dataset.sessionAction;
  if (action === 'delete' && !confirm(t('sessions.deleteConfirm'))) return;
  button.disabled = true;
  try {
    if (action === 'export') {
      await downloadSession({ id: session.id });
    } else if (action === 'delete') {
      await apiPost('/sessions/delete', { id: session.id });
      await loadSessions(sessionPage);
      document.getElementById('session-import').focus();
      showToast(t('sessions.deleted'), 'success');
    } else {
      const response = await apiPost('/sessions/open', { id: session.id });
      await resetScanState();
      await loadScanResults(response.job_id);
      showSection('recovery');
      document.getElementById('scan-results').querySelector('h2').scrollIntoView({ block: 'nearest' });
    }
  } catch (error) {
    showToast(error.message, 'error');
  } finally {
    button.disabled = false;
  }
}
document.getElementById('session-import').onclick = () => sessionFile.click();
sessionFile.onchange = async () => {
  const file = sessionFile.files[0];
  sessionFile.value = '';
  if (!file) return;
  if (file.size > 64 * 1024 * 1024) {
    showToast(t('sessions.invalid'), 'error');
    return;
  }
  let body;
  try { body = JSON.parse(await file.text()); }
  catch { showToast(t('sessions.invalid'), 'error'); return; }
  try {
    await apiPost('/sessions/import?save=1', body);
    await loadSessions();
    showToast(t('sessions.imported'), 'success');
  } catch (error) { showToast(error.message, 'error'); }
};
async function downloadSession(body) {
  const { session } = await apiPost('/sessions/export', body);
  const url = URL.createObjectURL(new Blob([JSON.stringify(session)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = `RevivaX-${session.id}.session.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
document.getElementById('session-export').onclick = async () => {
  document.querySelector('.results-export').open = false;
  try {
    await downloadSession({ job_id: state.currentJob });
  } catch (error) {
    showToast(error.message, 'error');
  }
};

async function recoverSelected(indices = Array.from(state.selectedFiles)) {
  if (state.currentScanMeta?.readable === false) return;
  if (!indices.length) { showToast(t('recovery.selectAtLeastOne'), 'warning'); return; }
  const destination = document.getElementById('recovery-output-dir');
  const outputDir = destination.value.trim();
  if (!outputDir) {
    destination.focus();
    showToast(t('recovery.outputRequired'), 'warning');
    return;
  }
  const attemptRepair = document.getElementById('recovery-attempt-repair').checked;
  const alternatives = document.getElementById('recovery-export-alternatives');
  try {
    const response = await apiPost('/recover/start', {
      indices, output_dir: outputDir, job_id: state.currentJob, attempt_repair: attemptRepair,
      export_alternatives: !alternatives.disabled && alternatives.checked,
    });
    if (response.success) {
      document.getElementById('recovery-errors').classList.add('hidden');
      document.getElementById('recovery-repair-summary').classList.add('hidden');
      showToast(response.message, 'success');
      pollRecoveryResults();
    } else throw new Error(response.error);
  } catch (error) { showToast(`${t('common.error')}: ${error.message}`, 'error'); }
}

async function exportForensicReport() {
  try {
    const report = await apiPost('/export/results', { format: 'forensic', job_id: state.currentJob });
    if (!report.success) throw new Error(report.error);
    const download = document.createElement('a');
    download.href = report.download_url;
    download.download = report.filename;
    download.click();
  } catch (error) {
    showToast(`${t('common.error')}: ${error.message}`, 'error');
  }
}

function pollRecoveryResults() {
  resetRecoveryResultsPolling();
  recoveryResultsPollTimer = setTimeout(async () => {
    const response = await loadRecoveryResults();
    if (response?.pending) {
      pollRecoveryResults();
    }
  }, 1000);
}

async function loadRecoveryResults() {
  try {
    const response = await apiGet('/recover/results');
    if (response.success && !response.pending) {
      resetRecoveryResultsPolling();
      const successful = response.results.filter(r => r.success).length;
      document.getElementById('recovered-files').textContent = successful;
      const failed = response.total - successful;
      const repairs = response.results.map(item => item.repair).filter(Boolean);
      const alternatives = response.results.flatMap(item => item.alternative_reconstructions || []);
      const outcomes = [
        ['recovery.repairedCopies', repairs.filter(item => item.repaired_path).length],
        ['recovery.missingVideoIndex', repairs.filter(item => item.operation === 'missing_video_index').length],
        ['recovery.repairErrors', repairs.filter(item => item.operation === 'repair_error').length],
        ['recovery.alternativesSaved', alternatives.filter(item => item.path).length],
        ['recovery.alternativesFailed', alternatives.filter(item => item.error).length],
      ];
      const summary = document.getElementById('recovery-repair-summary');
      summary.textContent = outcomes.filter(([, count]) => count > 0)
        .map(([key, count]) => t(key, { count })).join(' ');
      summary.classList.toggle('hidden', !summary.textContent);
      if (failed) {
        showToast(t('recovery.resultsFailed', { count: failed }), 'error');
        const details = document.getElementById('recovery-errors');
        details.textContent = response.results.filter(item => !item.success)
          .map(item => `0x${item.source_offset.toString(16).toUpperCase()} ? ${item.error_message}`).join('\n');
        details.classList.remove('hidden');
      }
      if (successful) showToast(t('recovery.resultsSuccess', { count: successful }), 'success');
    }
    return response;
  } catch (error) {
    resetRecoveryResultsPolling();
    showToast(`${t('common.error')}: ${error.message}`, 'error');
    return null;
  }
}

async function loadSmartData() {
  const container = document.getElementById('smart-container');
  if (!container) return;
  apiGet('/smart/status').then(({ engine }) => {
    if (!['bundled', 'system', 'windows', 'unavailable'].includes(engine)) return;
    const detail = document.getElementById('smart-engine');
    const label = document.getElementById('smart-engine-label');
    label.dataset.i18n = `smart.engine.${engine}`;
    label.textContent = t(label.dataset.i18n);
    detail.hidden = false;
  }).catch(error => console.debug('SMART status unavailable', error));
  container.innerHTML = `
    <div class="empty-state" role="status">
      <i class="fas fa-circle-notch fa-spin" aria-hidden="true"></i>
      <p class="text-gray-400">${t('smart.loading')}</p>
    </div>`;
  try {
    const response = await apiGet('/smart');
    if (response.success && response.available) {
      displaySmartData(response.data);
    } else {
      container.innerHTML = `
        <div class="workspace-panel empty-state">
          <i class="fas fa-hard-drive" aria-hidden="true"></i>
          <h2>${t('smart.unavailableTitle')}</h2>
          <p>${escapeHtml(response.message || t('smart.unavailableMessage'))}</p>
          <p class="text-sm text-gray-500 mt-2">${t('smart.installHint')}</p>
        </div>`;
    }
  } catch (error) {
    container.innerHTML = `
      <div class="workspace-panel empty-state">
        <i class="fas fa-circle-exclamation" aria-hidden="true"></i>
        <h2>${t('common.error')}</h2>
        <p>${escapeHtml(error.message)}</p>
      </div>`;
  }
}

function displaySmartData(data) {
  const container = document.getElementById('smart-container');
  if (!container) return;

  // Build drive-letter lookup from state.drives (mountpoint ↔ device)
  const mpByIdx = {};  // index → mountpoint  e.g. { 0: 'C:', 1: 'D:' }
  state.drives.forEach((d, i) => {
    if (d.mountpoint) {
      const mp = d.mountpoint.replace(/\\$/, '');
      mpByIdx[i] = mp;
    }
  });
  // Detect system/OS drive letter
  const sysDrive = (state.drives.find(d => d.is_system) || state.drives[0]);
  const sysMp = sysDrive?.mountpoint ? sysDrive.mountpoint.replace(/\\$/, '') : 'C:';

  const metrics = [
    ['total_drives', 'smart.totalDrives', 'fa-hard-drive', ''],
    ['healthy', 'smart.healthy', 'fa-circle-check', 'tone-success'],
    ['warning', 'smart.alerts', 'fa-triangle-exclamation', 'tone-warning'],
    ['critical', 'smart.criticals', 'fa-circle-exclamation', 'tone-danger'],
  ];
  let html = `
    <dl class="smart-summary metric-grid">
      ${metrics.map(([key, label, icon, tone]) => `
        <div class="metric-item ${tone}">
          <dt><i class="fas ${icon}" aria-hidden="true"></i><span>${t(label)}</span></dt>
          <dd>${Number(data[key] || 0)}</dd>
        </div>`).join('')}
    </dl>`;
  if (!data.drives.length) {
    html += `<div class="workspace-panel empty-state"><i class="fas fa-hard-drive" aria-hidden="true"></i><h2>${t('smart.noDrives')}</h2></div>`;
  }

  data.drives.forEach((drive, idx) => {
    const sBadge = { healthy: 'tone-success', warning: 'tone-warning', critical: 'tone-danger' }[drive.overall_status] || '';
    const sLabel = {
      healthy: t('smart.healthy'),
      warning: t('smart.warning'),
      critical: t('smart.critical'),
    }[drive.overall_status] || t('smart.unknown');

    // Resolve drive letter: use index lookup as best available heuristic
    const mountpoint = drive.mountpoint || mpByIdx[idx] || null;
    const displayLetter = mountpoint ? mountpoint.replace(/\\$/, '') : null;

    // System drive detection: index 0 or flagged
    const isOs = drive.is_system === true ||
      (displayLetter && sysMp && displayLetter.toUpperCase() === sysMp.toUpperCase());

    // Subtitle: letter (C:) + device path
    const subtitle = displayLetter
      ? `${escapeHtml(displayLetter)} <span class="font-mono text-gray-400 text-xs">${escapeHtml(drive.device || '')}</span>`
      : `<span class="font-mono text-gray-500">${escapeHtml(drive.device || t('smart.diskUnknown'))}</span>`;

    // Temperature
    const temp = drive.temperature;
    const tempLabel = temp != null ? `${temp}°C` : null;
    const tempColor = temp != null ? (temp >= 55 ? 'text-danger' : temp >= 45 ? 'text-warning' : 'text-success') : 'text-gray-500';
    const tempNote = temp != null ? (temp >= 55 ? t('smart.tempCritical') : temp >= 45 ? t('smart.tempHigh') : t('smart.tempIdeal')) : t('common.notAvailable');

    // Integrity (SSDs Wear)
    const integrity = (drive.is_ssd && Number.isFinite(drive.estimated_life_percent))
      ? Math.max(0, Math.min(100, drive.estimated_life_percent))
      : null;

    // Power cycles
    const cycles = drive.power_cycle_count != null ? drive.power_cycle_count : null;
    const issueSummary = summarizeSmartIssues(drive);
    const diagnosis = buildSmartDiagnosis(drive);
    const severity = getSmartSeverity(drive);
    const recommendation = buildSmartRecommendation(drive);
    const severityClass = {
      critical: 'bg-danger/15 text-danger border border-danger/25',
      warning: 'bg-warning/15 text-warning border border-warning/25',
      watch: 'bg-primary/15 text-primary border border-primary/25',
      healthy: 'bg-success/15 text-success border border-success/25',
    }[severity.tone] || 'bg-gray-700 text-gray-300 border border-gray-600';

    const driveType = drive.is_ssd ? 'SSD' : 'HDD';

    html += `
    <article class="smart-device">
        <header class="smart-device-header">
          <div class="smart-identity">
            <div class="smart-device-icon"><i class="fas fa-hard-drive" aria-hidden="true"></i></div>
            <div>
              <div class="flex items-center gap-2 flex-wrap mb-1">
                <h2 class="font-bold text-lg leading-tight">${escapeHtml(drive.model || t('smart.diskUnknown'))}</h2>
                ${isOs ? `<span class="status-pill">${t('smart.systemDrive')}</span>` : ''}
              </div>
              <div class="flex items-center gap-2 flex-wrap text-sm">
                ${subtitle}
                <span class="text-xs px-1.5 py-0.5 bg-gray-800 rounded text-gray-400">${driveType}</span>
              </div>
            </div>
          </div>
          <span class="status-pill ${sBadge}">${sLabel}</span>
        </header>

        <div class="inline-notice mb-4 ${drive.overall_status === 'critical' ? 'border-danger/25 bg-danger/8' : drive.overall_status === 'warning' ? 'border-warning/25 bg-warning/8' : 'border-primary/15 bg-primary/6'}">
          <div class="flex items-start justify-between gap-3 mb-2">
            <div class="text-xs uppercase tracking-wide text-gray-500">${t('smart.diagnosisTitle')}</div>
            <span class="px-2.5 py-1 rounded-full text-xs font-medium ${severityClass}">${severity.label}</span>
          </div>
          <div class="text-sm text-gray-200">${diagnosis}</div>
          <div class="text-xs text-gray-400 mt-2">${t('smart.nextAction')}: ${recommendation}</div>
        </div>

        <div class="smart-metrics">
          <div class="bg-gray-800/50 rounded-lg p-3">
            <div class="text-xs text-gray-500 mb-1 flex items-center gap-1.5">
              <i class="fas fa-database text-gray-600"></i> ${t('smart.capacity')}
            </div>
            <div class="font-bold">${drive.capacity_formatted || t('common.notAvailable')}</div>
          </div>
          <div class="bg-gray-800/50 rounded-lg p-3">
            <div class="text-xs text-gray-500 mb-1 flex items-center gap-1.5">
              <i class="fas fa-temperature-half text-gray-600"></i> ${t('smart.temperature')}
            </div>
            <div class="font-bold ${tempColor}">${tempLabel || t('common.notAvailable')}</div>
            <div class="text-xs text-gray-500 mt-0.5">${tempNote}</div>
          </div>
          <div class="bg-gray-800/50 rounded-lg p-3">
            <div class="text-xs text-gray-500 mb-1 flex items-center gap-1.5">
              <i class="fas fa-clock text-gray-600"></i> ${t('smart.powerOn')}
            </div>
            <div class="font-bold">${drive.power_on_hours_formatted || t('common.notAvailable')}</div>
            <div class="text-xs text-gray-500 mt-0.5">${drive.power_on_hours_raw != null ? t('smart.totalHours', { hours: drive.power_on_hours_raw }) : t('common.notAvailable')}</div>
          </div>
          <div class="bg-gray-800/50 rounded-lg p-3">
            <div class="text-xs text-gray-500 mb-1 flex items-center gap-1.5">
              <i class="fas fa-power-off text-gray-600"></i> ${t('smart.powerCycles')}
            </div>
            <div class="font-bold">${cycles != null ? cycles : t('common.notAvailable')}</div>
            <div class="text-xs text-gray-500 mt-0.5">${cycles == null ? t('smart.notSupported') : t('smart.onOff')}</div>
          </div>
        ${integrity != null ? `
          <div class="bg-gray-800/50 rounded-lg p-3">
              <div class="text-xs text-gray-500 mb-0.5 flex items-center gap-1.5">
                <i class="fas fa-heart-pulse text-gray-600"></i> ${t('smart.integrity')}
              </div>
              <div class="font-bold">${integrity}%</div>
              <div class="text-xs text-gray-500">${integrity >= 70 ? t('smart.integrityGood') : integrity >= 40 ? t('smart.integrityFair') : t('smart.integrityCritical')}</div>
          </div>` : ''}
        </div>

        ${issueSummary.length > 0 ? `
        <div class="mt-5 pt-4 border-t border-gray-800">
          <h4 class="text-sm font-medium text-gray-400 mb-3">${t('smart.attentionFactors')}</h4>
          <div class="flex flex-wrap gap-2">
            ${issueSummary.map(issue => `
              <span class="px-2.5 py-1 rounded-full text-xs font-medium ${drive.overall_status === 'critical' ? 'bg-danger/15 text-danger border border-danger/25' : 'bg-warning/15 text-warning border border-warning/25'}">${issue}</span>
            `).join('')}
          </div>
        </div>` : ''}

        ${renderSmartExtraMetrics(drive)}
        ${drive.attributes?.length ? renderSmartAttributes(drive.attributes) : ''}
    </article>`;
  });

  container.innerHTML = html;
}

function renderSmartAttributes(attrs) {
  const filtered = attrs.filter(a => a.is_critical || a.is_warning);
  if (filtered.length === 0) return '';
  return `
    <details class="smart-detail mt-5 pt-4 border-t border-gray-700">
      <summary class="text-sm font-semibold text-gray-300 mb-3">${t('smart.relevantAttributes')}</summary>
      <div class="space-y-1">
        ${filtered.slice(0, 8).map(a => `
          <div class="flex items-center justify-between text-xs py-1 px-2 rounded ${a.is_critical ? 'bg-danger/10' : 'bg-warning/10'}">
            <span class="${a.is_critical ? 'text-danger' : 'text-warning'}">${escapeHtml(formatSmartAttributeName(a.name))}</span>
            <span class="font-mono">${escapeHtml(a.raw_value)}</span>
          </div>`).join('')}
      </div>
    </details>`;
}

function formatSmartAttributeName(name) {
  const mapping = {
    Reallocated_Sector_Ct: t('smart.attr.reallocated'),
    Current_Pending_Sector: t('smart.attr.pending'),
    Offline_Uncorrectable: t('smart.attr.offlineUncorrectable'),
    UDMA_CRC_Error_Count: t('smart.attr.crcErrors'),
    Temperature_Celsius: t('smart.attr.temperature'),
    Airflow_Temperature_Cel: t('smart.attr.temperature'),
  };
  return mapping[name] || String(name || '').replaceAll('_', ' ');
}

function summarizeSmartIssues(drive) {
  const issues = [];
  const attrs = Array.isArray(drive.attributes) ? drive.attributes : [];

  attrs.forEach(attr => {
    if (!(attr.is_warning || attr.is_critical)) return;
    if (attr.name === 'Reallocated_Sector_Ct') {
      issues.push(t('smart.issue.reallocated', { count: attr.raw_value }));
    } else if (attr.name === 'Current_Pending_Sector') {
      issues.push(t('smart.issue.pending', { count: attr.raw_value }));
    } else if (attr.name === 'Offline_Uncorrectable') {
      issues.push(t('smart.issue.offlineUncorrectable', { count: attr.raw_value }));
    } else if (attr.name === 'UDMA_CRC_Error_Count') {
      issues.push(t('smart.issue.crcErrors', { count: attr.raw_value }));
    } else if (attr.name === 'Temperature_Celsius' || attr.name === 'Airflow_Temperature_Cel') {
      issues.push(t('smart.issue.temperature', { count: attr.raw_value }));
    } else {
      issues.push(`${formatSmartAttributeName(attr.name)}: ${attr.raw_value}`);
    }
  });

  if (drive.media_errors > 0) {
    issues.push(t('smart.issue.mediaErrors', { count: drive.media_errors }));
  }
  if (drive.is_ssd && drive.percentage_used != null && drive.percentage_used >= 80) {
    issues.push(t('smart.issue.percentageUsed', { count: drive.percentage_used }));
  }

  return issues.slice(0, 4);
}

function getSmartAttrRaw(drive, attrName) {
  const attrs = Array.isArray(drive.attributes) ? drive.attributes : [];
  const attr = attrs.find(item => item.name === attrName);
  return attr ? Number(attr.raw_value) || 0 : 0;
}

function buildSmartDiagnosis(drive) {
  const reallocated = getSmartAttrRaw(drive, 'Reallocated_Sector_Ct');
  const pending = getSmartAttrRaw(drive, 'Current_Pending_Sector');
  const offline = getSmartAttrRaw(drive, 'Offline_Uncorrectable');
  const crc = getSmartAttrRaw(drive, 'UDMA_CRC_Error_Count');
  const temp = Number.isFinite(drive.temperature) ? drive.temperature : null;
  const used = Number.isFinite(drive.percentage_used) ? drive.percentage_used : null;
  const powerHours = Number.isFinite(drive.power_on_hours_raw) ? drive.power_on_hours_raw : null;

  if (drive.overall_status === 'critical') {
    if (pending > 0 || offline > 0 || (drive.media_errors || 0) > 0) {
      return t('smart.diagnosis.criticalDataRisk');
    }
    return t('smart.diagnosis.criticalGeneral');
  }

  if (drive.overall_status === 'warning') {
    if (pending > 0 || offline > 0) {
      return t('smart.diagnosis.warningSurface');
    }
    if (reallocated > 0) {
      return t('smart.diagnosis.warningReallocated', { count: reallocated });
    }
    if (temp != null && temp >= 50) {
      return t('smart.diagnosis.warningTemperature', { temp });
    }
    if (drive.is_ssd && used != null && used >= 80) {
      return t('smart.diagnosis.warningWear', { used });
    }
    if (crc > 0) {
      return t('smart.diagnosis.warningCrc', { count: crc });
    }
    return t('smart.diagnosis.warningGeneral');
  }

  if (drive.overall_status === 'healthy') {
    if (drive.is_ssd && used != null) {
      return t('smart.diagnosis.healthySsd', { used });
    }
    if (powerHours != null && powerHours >= 50000) {
      return t('smart.diagnosis.healthyHighHours', { hours: powerHours });
    }
    return t('smart.diagnosis.healthyGeneral');
  }

  return t('smart.diagnosis.unknown');
}

function getSmartSeverity(drive) {
  const pending = getSmartAttrRaw(drive, 'Current_Pending_Sector');
  const offline = getSmartAttrRaw(drive, 'Offline_Uncorrectable');
  const mediaErrors = Number.isFinite(drive.media_errors) ? drive.media_errors : 0;
  const reallocated = getSmartAttrRaw(drive, 'Reallocated_Sector_Ct');
  const used = Number.isFinite(drive.percentage_used) ? drive.percentage_used : null;
  const temp = Number.isFinite(drive.temperature) ? drive.temperature : null;
  const crc = getSmartAttrRaw(drive, 'UDMA_CRC_Error_Count');
  const powerHours = Number.isFinite(drive.power_on_hours_raw) ? drive.power_on_hours_raw : null;

  if (drive.overall_status === 'critical' || pending > 0 || offline > 0 || mediaErrors > 0) {
    return { tone: 'critical', label: t('smart.severity.high') };
  }
  if (reallocated > 0 || (drive.is_ssd && used != null && used >= 80) || (temp != null && temp >= 50)) {
    return { tone: 'warning', label: t('smart.severity.moderate') };
  }
  if (crc > 0 || (powerHours != null && powerHours >= 50000)) {
    return { tone: 'watch', label: t('smart.severity.preventive') };
  }
  return { tone: 'healthy', label: t('smart.severity.low') };
}

function buildSmartRecommendation(drive) {
  const pending = getSmartAttrRaw(drive, 'Current_Pending_Sector');
  const offline = getSmartAttrRaw(drive, 'Offline_Uncorrectable');
  const mediaErrors = Number.isFinite(drive.media_errors) ? drive.media_errors : 0;
  const reallocated = getSmartAttrRaw(drive, 'Reallocated_Sector_Ct');
  const used = Number.isFinite(drive.percentage_used) ? drive.percentage_used : null;
  const temp = Number.isFinite(drive.temperature) ? drive.temperature : null;
  const crc = getSmartAttrRaw(drive, 'UDMA_CRC_Error_Count');
  const powerHours = Number.isFinite(drive.power_on_hours_raw) ? drive.power_on_hours_raw : null;

  if (drive.overall_status === 'critical' || pending > 0 || offline > 0 || mediaErrors > 0) {
    return t('smart.recommendation.backupNow');
  }
  if (reallocated > 0) {
    return t('smart.recommendation.monitorReallocated');
  }
  if (drive.is_ssd && used != null && used >= 80) {
    return t('smart.recommendation.planReplacement');
  }
  if (temp != null && temp >= 50) {
    return t('smart.recommendation.checkCooling');
  }
  if (crc > 0) {
    return t('smart.recommendation.checkCable');
  }
  if (powerHours != null && powerHours >= 50000) {
    return t('smart.recommendation.preventiveMonitor');
  }
  return t('smart.recommendation.keepMonitoring');
}

function renderSmartExtraMetrics(drive) {
  const items = [];
  if (drive.available_spare != null) {
    items.push({
      icon: 'fa-shield-halved',
      label: t('smart.availableSpare'),
      value: `${drive.available_spare}%`,
      note: drive.available_spare <= 10 ? t('smart.critical') : t('common.available'),
    });
  }
  if (drive.percentage_used != null) {
    items.push({
      icon: 'fa-chart-line',
      label: t('smart.percentageUsed'),
      value: `${drive.percentage_used}%`,
      note: t('smart.usedWear'),
    });
  }
  if (drive.unsafe_shutdowns != null) {
    items.push({
      icon: 'fa-power-off',
      label: t('smart.unsafeShutdowns'),
      value: `${drive.unsafe_shutdowns}`,
      note: t('smart.shutdownEvents'),
    });
  }
  if (drive.media_errors != null) {
    items.push({
      icon: 'fa-triangle-exclamation',
      label: t('smart.mediaErrors'),
      value: `${drive.media_errors}`,
      note: drive.media_errors > 0 ? t('smart.attentionRecommended') : t('smart.noneDetected'),
    });
  }
  if (drive.error_log_entries != null) {
    items.push({
      icon: 'fa-file-lines',
      label: t('smart.errorLogEntries'),
      value: `${drive.error_log_entries}`,
      note: t('smart.controllerHistory'),
    });
  }

  if (items.length === 0) return '';

  return `
    <div class="mt-5 pt-4 border-t border-gray-800">
      <h4 class="text-sm font-medium text-gray-400 mb-3">${t('smart.additionalMetrics')}</h4>
      <div class="smart-metrics">
        ${items.map(item => `
          <div class="bg-gray-800/50 rounded-lg p-3">
            <div class="text-xs text-gray-500 mb-1 flex items-center gap-1.5">
              <i class="fas ${item.icon} text-gray-600"></i> ${item.label}
            </div>
            <div class="font-bold">${item.value}</div>
            <div class="text-xs text-gray-500 mt-0.5">${item.note}</div>
          </div>
        `).join('')}
      </div>
    </div>`;
}

let logPage = 1;
let logRequest = 0;

async function loadLogs(page = logPage) {
  const request = ++logRequest;
  const content = document.getElementById('logs-content');
  const pager = document.getElementById('logs-pager');
  content.setAttribute('aria-busy', 'true');
  if (pager.hidden) {
    content.innerHTML = `<div class="empty-state" role="status"><i class="fas fa-circle-notch fa-spin" aria-hidden="true"></i><p>${t('logs.loading')}</p></div>`;
  }
  try {
    const response = await apiGet(`/logs?page=${page}`);
    if (request !== logRequest) return false;
    if (!response.success) throw new Error(response.error || t('common.error'));
    logPage = response.page;
    renderPager('logs-pager', logPage, response.total, response.page_size, loadLogs);
    if (!response.logs.length) {
      content.innerHTML = `<div class="empty-state"><i class="fas fa-file-lines" aria-hidden="true"></i><h2>${t('logs.noneAvailable')}</h2></div>`;
      return true;
    }
    content.innerHTML = response.logs.map((log, fileIndex) => {
      const lines = log.lines.map(parseLogLine);
      return `
        <article class="log-file">
          <header class="log-file-header">
            <h3><i class="fas fa-file-lines mr-1.5" aria-hidden="true"></i>${escapeHtml(log.filename)}</h3>
            <button type="button" data-delete-log class="log-delete">
              <i class="fas fa-trash mr-1" aria-hidden="true"></i>${t('logs.delete')}
            </button>
          </header>
          <ul>${lines.map((line, index) => {
            const report = log.reports?.[index];
            return `
            <li class="log-entry">
              <time>${escapeHtml(line.time || '—')}</time>
              <span class="status-pill log-entry-level ${_levelClass(line.level)}">${escapeHtml(line.level)}</span>
              <div class="log-message">${report ? `
                <span>${t('logs.reportSaved')}</span>
                <button type="button" class="log-report-path" data-report="${fileIndex}:${index}">
                  <i class="fas fa-folder-open" aria-hidden="true"></i><span>${escapeHtml(report.path)}</span>
                </button>
                <button type="button" class="log-copy-path" data-copy-folder="${fileIndex}:${index}">
                  <i class="fas fa-copy" aria-hidden="true"></i><span>${t('logs.copyFolder')}</span>
                </button>` : escapeHtml(line.message)}</div>
            </li>`;
          }).join('')}</ul>
        </article>`;
    }).join('');
    content.querySelectorAll('[data-delete-log]').forEach((button, index) => {
      const { filename } = response.logs[index];
      button.setAttribute('aria-label', t('logs.deleteFile', { filename }));
      button.addEventListener('click', () => deleteLog(filename));
    });
    content.querySelectorAll('[data-report], [data-copy-folder]').forEach(button => {
      const [file, row] = (button.dataset.report ?? button.dataset.copyFolder).split(':');
      const report = response.logs[file].reports[row];
      if (button.hasAttribute('data-report')) {
        button.setAttribute('aria-label', t('logs.revealReport', { filename: report.filename }));
        button.addEventListener('click', async () => {
          try {
            await apiPost('/logs/reveal', { filename: report.filename });
          } catch (error) {
            showToast(error.message, 'error');
          }
        });
      } else {
        button.addEventListener('click', async () => {
          try {
            await navigator.clipboard.writeText(report.folder);
            showToast(t('logs.folderCopied'), 'success');
          } catch {
            showToast(t('logs.copyError'), 'error');
          }
        });
      }
    });
    return true;
  } catch (error) {
    if (request !== logRequest) return false;
    pager.hidden = true;
    content.textContent = `${t('common.error')}: ${error.message}`;
    return false;
  } finally {
    if (request === logRequest) content.setAttribute('aria-busy', 'false');
  }
}

async function deleteLog(filename) {
  if (!confirm(t('logs.deleteConfirm', { filename }))) return;
  try {
    const res = await apiPost('/logs/delete', { filename });
    if (res.success) { showToast(t('logs.deleted'), 'success'); loadLogs(); }
    else showToast(res.error || `${t('common.error')}`, 'error');
  } catch (e) { showToast(`${t('common.error')}: ${e.message}`, 'error'); }
}

async function clearAllLogs() {
  if (!confirm(t('logs.clearConfirm'))) return;
  try {
    const res = await apiPost('/logs/clear');
    if (res.success) { showToast(t('logs.updated'), 'success'); loadLogs(1); }
    else showToast(res.error || `${t('common.error')}`, 'error');
  } catch (e) { showToast(`${t('common.error')}: ${e.message}`, 'error'); }
}
async function refreshLogs() {
  if (await loadLogs(1)) showToast(t('logs.updated'), 'success');
}

function parseLogLine(line) {
  const match = line.match(/^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})[,.\d]*\s+-\s+\S+\s+-\s+(\w+)\s+-\s+(.+)$/);
  if (match) return { time: match[1], level: match[2].toUpperCase(), message: match[3] };
  return { time: '', level: 'INFO', message: line };
}

function _levelClass(level) {
  return { ERROR: 'tone-danger', CRITICAL: 'tone-danger', WARNING: 'tone-warning' }[level] || '';
}

function setScanSource(source) {
  document.getElementById('scan-source').value = source;
  const drivePanel  = document.getElementById('src-drive-panel');
  const folderPanel = document.getElementById('src-folder-panel');
  const btnDrive    = document.getElementById('src-btn-drive');
  const btnFolder   = document.getElementById('src-btn-folder');
  const isFolder = source === 'folder';
  drivePanel.classList.toggle('hidden', isFolder);
  folderPanel.classList.toggle('hidden', !isFolder);
  btnDrive.setAttribute('aria-pressed', String(!isFolder));
  btnFolder.setAttribute('aria-pressed', String(isFolder));
  renderFolderScanLegend();
  toggleForensicImageOptions();
  updateRawFragmentsOption();
}

async function browseFolderNative(inputId = 'scan-folder-path') {
  try {
    showToast(t('browse.opening'), 'info');
    const res = await apiPost('/browse-folder', {});
    if (res.success && res.path) {
      const input = document.getElementById(inputId);
      if (input) input.value = res.path;
      renderFolderScanLegend();
    } else if (!res.cancelled) {
      showToast(res.error || t('browse.failed'), 'warning');
    }
  } catch (e) { showToast(`${t('common.error')}: ${e.message}`, 'error'); }
}

async function clearScanResults() {
  await resetScanState({ clearServer: true });
}

function escapeHtml(text) {
  const d = document.createElement('div'); d.textContent = text; return d.innerHTML;
}


function showToast(message, type = 'info') {
  const container = document.getElementById('toast-container');
  if (!container) return;
  // Deduplicate: skip if same message is already showing
  const existing = Array.from(container.children).find(el => el.textContent.trim() === message.trim());
  if (existing) return;
  const toast = document.createElement('div');
  const tones = { success: 'tone-success', error: 'tone-danger', warning: 'tone-warning', info: '' };
  const icons = {success:'fa-check-circle',error:'fa-times-circle',warning:'fa-exclamation-triangle',info:'fa-info-circle'};
  toast.className = `toast-notice slide-in ${tones[type]}`;
  toast.innerHTML = `<i class="fas ${icons[type]}" aria-hidden="true"></i><span></span>`;
  toast.querySelector('span').textContent = message;
  container.appendChild(toast);
  setTimeout(() => {
    toast.remove();
  }, 4000);
}

function disableScanControls() {
  const btn = document.getElementById('start-scan-btn');
  if (btn) { btn.disabled = true; btn.classList.add('opacity-50','cursor-not-allowed'); }
  renderScanControlStatus('scanning');
  const dsel = document.getElementById('scan-drive');
  const msel = document.getElementById('scan-mode');
  const fsel = document.getElementById('scan-folder-path');
  const browseBtn = document.getElementById('browse-folder-btn');
  const sourceDriveBtn = document.getElementById('src-btn-drive');
  const sourceFolderBtn = document.getElementById('src-btn-folder');
  const imageFirst = document.getElementById('forensic-image-first');
  const imageDir = document.getElementById('forensic-image-dir');
  const imageBrowseBtn = document.getElementById('browse-image-folder-btn');
  if (dsel) dsel.disabled = true;
  if (msel) msel.disabled = true;
  if (fsel) fsel.disabled = true;
  if (browseBtn) browseBtn.disabled = true;
  if (sourceDriveBtn) sourceDriveBtn.disabled = true;
  if (sourceFolderBtn) sourceFolderBtn.disabled = true;
  if (imageFirst) imageFirst.disabled = true;
  if (imageDir) imageDir.disabled = true;
  if (imageBrowseBtn) imageBrowseBtn.disabled = true;
  updateRawFragmentsOption();
}

function enableScanControls() {
  const btn = document.getElementById('start-scan-btn');
  if (btn) { btn.disabled = false; delete btn.dataset.scanStatus; btn.classList.remove('opacity-50','cursor-not-allowed'); btn.innerHTML = `<i class="fas fa-play mr-2"></i>${t('recovery.start')}`; }
  scanControlStatus = 'idle';
  document.getElementById('pause-btn').disabled = false;
  document.getElementById('stop-btn').disabled = false;
  const dsel = document.getElementById('scan-drive');
  const msel = document.getElementById('scan-mode');
  const fsel = document.getElementById('scan-folder-path');
  const browseBtn = document.getElementById('browse-folder-btn');
  const sourceDriveBtn = document.getElementById('src-btn-drive');
  const sourceFolderBtn = document.getElementById('src-btn-folder');
  const imageFirst = document.getElementById('forensic-image-first');
  const imageDir = document.getElementById('forensic-image-dir');
  const imageBrowseBtn = document.getElementById('browse-image-folder-btn');
  if (dsel) dsel.disabled = false;
  if (msel) msel.disabled = false;
  if (fsel) fsel.disabled = false;
  if (browseBtn) browseBtn.disabled = false;
  if (sourceDriveBtn) sourceDriveBtn.disabled = false;
  if (sourceFolderBtn) sourceFolderBtn.disabled = false;
  if (imageFirst) imageFirst.disabled = false;
  if (imageDir) imageDir.disabled = false;
  if (imageBrowseBtn) imageBrowseBtn.disabled = false;
  setScanSource(document.getElementById('scan-source')?.value || 'drive');
}
