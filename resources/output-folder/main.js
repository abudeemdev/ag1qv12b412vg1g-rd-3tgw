const { app, BrowserWindow, ipcMain, shell, Tray, Menu, nativeImage } = require('electron');
const path   = require('path');
const http   = require('http');
const net    = require('net');
const { spawn, spawnSync } = require('child_process');
const fs     = require('fs');

let mainWindow    = null;
let tray          = null;
let pythonProcess = null;
let flaskReady    = false;
let isQuitting    = false;
let PORT          = 7821;   // will be replaced with a free port at runtime

// ── Single instance lock ────────────────────────────────────────────────────
const gotLock = app.requestSingleInstanceLock();
if (!gotLock) { app.quit(); process.exit(0); }
app.on('second-instance', () => {
  if (mainWindow) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    if (!mainWindow.isVisible()) mainWindow.show();
    mainWindow.focus();
  } else createWindow();
});

// ── Logging ──────────────────────────────────────────────────────────────────
const logFile = path.join(app.getPath('userData'), 'cx3-cloner.log');
function log(...a) {
  const line = `[${new Date().toISOString()}] ${a.join(' ')}`;
  console.log(line);
  try { fs.appendFileSync(logFile, line + '\n'); } catch {}
}

// ── Find a FREE port (avoids zombie servers entirely) ───────────────────────
function findFreePort(start = 7821) {
  return new Promise((resolve) => {
    const tryPort = (p) => {
      const srv = net.createServer();
      srv.once('error', () => tryPort(p + 1));   // in use → next
      srv.once('listening', () => {
        srv.close(() => resolve(p));
      });
      srv.listen(p, '127.0.0.1');
    };
    tryPort(start);
  });
}

// ── Find Python ──────────────────────────────────────────────────────────────
function findPython() {
  const cands = process.platform === 'win32'
    ? ['python', 'py', 'python3'] : ['python3', 'python'];
  for (const c of cands) {
    try {
      const r = spawnSync(c, ['--version'], { encoding: 'utf8', timeout: 6000 });
      if (r.status === 0) { log('Python:', c, (r.stdout||r.stderr).trim()); return c; }
    } catch {}
  }
  return null;
}

// ── Find server.py ────────────────────────────────────────────────────────────
function findServerPy() {
  const cands = [
    path.join(process.resourcesPath || '', 'server.py'),
    path.join(__dirname, 'server.py'),
    path.join(app.getAppPath(), 'server.py'),
    path.join(path.dirname(process.execPath), 'server.py'),
  ];
  for (const p of cands) { try { if (fs.existsSync(p)) { log('server.py:', p); return p; } } catch {} }
  log('server.py NOT found:', cands.join(' | '));
  return null;
}

// ── Check / install deps (cached after first success) ──────────────────────
const depsFlag = path.join(app.getPath('userData'), '.deps_ok');
function depsOk(py) {
  // If we verified deps before, skip the slow Python check
  if (fs.existsSync(depsFlag)) return true;
  try {
    const ok = spawnSync(py, ['-c', 'import flask,aiohttp,flask_cors'], { timeout: 8000 }).status === 0;
    if (ok) { try { fs.writeFileSync(depsFlag, '1'); } catch {} }
    return ok;
  } catch { return false; }
}
function installDeps(py) {
  log('Installing deps...');
  try {
    const r = spawnSync(py, ['-m','pip','install','flask','flask-cors','aiohttp','rich','-q','--disable-pip-version-check'],
      { encoding: 'utf8', timeout: 150000, windowsHide: true });
    if (r.status === 0) { try { fs.writeFileSync(depsFlag, '1'); } catch {} }
    return r.status === 0;
  } catch (e) { log('pip err:', e.message); return false; }
}

// ── Wait for OUR Flask (verify it's ours via a unique marker) ────────────────
function waitForFlask(ms = 30000) {
  return new Promise((resolve, reject) => {
    const deadline = Date.now() + ms;
    const check = () => {
      const req = http.get(`http://127.0.0.1:${PORT}/api/ping`, res => {
        let body = '';
        res.on('data', c => body += c);
        res.on('end', () => {
          if (res.statusCode === 200 && body.includes('CX3DEV')) {
            flaskReady = true; log('Flask ready on', PORT); resolve();
          } else retry();
        });
      });
      req.on('error', retry);
      req.setTimeout(1000, () => { req.destroy(); retry(); });
      function retry() { Date.now() > deadline ? reject(new Error('Backend did not start in time')) : setTimeout(check, 250); }
    };
    check();
  });
}

// ── Start Flask ───────────────────────────────────────────────────────────────
async function startFlask() {
  if (pythonProcess) { try { pythonProcess.kill(); } catch {} pythonProcess = null; }
  flaskReady = false;

  const py = findPython();
  if (!py) throw new Error('Python not found.\nInstall Python 3.9+ from python.org and check "Add to PATH".');

  const spy = findServerPy();
  if (!spy) throw new Error('server.py not found next to the app.');

  if (!depsOk(py)) { setStatus('Installing Python packages...'); installDeps(py); }

  // Pick a guaranteed-free port (immune to zombie servers)
  PORT = await findFreePort(7821);
  log('Using free port:', PORT);
  setStatus('Starting backend...');

  pythonProcess = spawn(py, [spy], {
    env: { ...process.env, CX3_NO_BROWSER: '1', CX3_PORT: String(PORT),
           PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
    stdio: 'pipe', windowsHide: true,
  });
  pythonProcess.stdout.on('data', d => log('[py]', d.toString().trim()));
  pythonProcess.stderr.on('data', d => log('[py!]', d.toString().trim()));
  pythonProcess.on('error', e => log('[py spawn]', e.message));
  pythonProcess.on('exit', (c,s) => { log('[py exit]', c, s); flaskReady = false; });

  await waitForFlask(30000);
}

function killFlask() {
  if (pythonProcess) { try { pythonProcess.kill(); } catch {} pythonProcess = null; flaskReady = false; log('Flask killed'); }
}

// ── Update loading status ─────────────────────────────────────────────────────
function setStatus(msg) {
  try { mainWindow?.webContents.executeJavaScript(
    `(()=>{const s=document.querySelector('.status');if(s)s.textContent=${JSON.stringify(msg)}})()`
  ).catch(()=>{}); } catch {}
}

// ── Error overlay ─────────────────────────────────────────────────────────────
function showError(err) {
  const m = String(err.message||err).replace(/\\/g,'\\\\').replace(/`/g,'\\`').replace(/\$/g,'\\$');
  mainWindow?.webContents.executeJavaScript(`
    (()=>{let e=document.getElementById('__err');if(!e){e=document.createElement('div');e.id='__err';
    e.style='position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:#1a0509;border:1px solid #ff4d6d;border-radius:12px;padding:14px 20px;color:#fca5a5;font:12px monospace;z-index:99999;max-width:560px;text-align:left;white-space:pre-wrap;box-shadow:0 8px 32px rgba(0,0,0,.6)';
    document.body.appendChild(e);}e.innerHTML='<b style="color:#ff4d6d">⚠ Backend Error</b><br>'+\`${m}\`+'<br><br><span style="color:#f59e0b">Log: ${logFile.replace(/\\/g,'\\\\')}</span><button onclick="this.parentElement.remove()" style="float:right;background:none;border:none;color:#888;cursor:pointer;font-size:16px">×</button>';})()
  `).catch(()=>{});
}

// ── Tray ──────────────────────────────────────────────────────────────────────
function trayIcon() {
  const p = path.join(__dirname, 'icon.png');
  if (fs.existsSync(p)) return nativeImage.createFromPath(p).resize({ width: 16, height: 16 });
  return nativeImage.createEmpty();
}
function buildMenu() {
  return Menu.buildFromTemplate([
    { label: 'CX3 Server Cloner', enabled: false },
    { label: 'cx3dev.xyz', enabled: false },
    { type: 'separator' },
    { label: mainWindow?.isVisible() ? 'Hide Window' : 'Show Window', click: toggleWin },
    { label: flaskReady ? 'Backend: Running' : 'Backend: Stopped', enabled: false },
    { type: 'separator' },
    { label: 'Restart Backend', click: async () => {
        killFlask(); updateTray();
        mainWindow?.loadFile(path.join(__dirname,'loading.html'));
        try { await startFlask(); mainWindow?.loadURL(`http://127.0.0.1:${PORT}`); }
        catch(e){ showError(e); mainWindow?.loadFile(path.join(__dirname,'cx3_discord_cloner.html')); }
        updateTray();
      } },
    { label: 'Reload UI', click: () => { if (flaskReady) mainWindow?.loadURL(`http://127.0.0.1:${PORT}`); else mainWindow?.reload(); } },
    { label: 'Open Log File', click: () => shell.openPath(logFile) },
    { type: 'separator' },
    { label: 'Quit', click: () => { isQuitting = true; killFlask(); app.quit(); } },
  ]);
}
function updateTray() { tray?.setContextMenu(buildMenu()); }
function toggleWin() {
  if (!mainWindow) { createWindow(); return; }
  if (mainWindow.isVisible() && mainWindow.isFocused()) mainWindow.hide();
  else { mainWindow.show(); mainWindow.focus(); if (mainWindow.isMinimized()) mainWindow.restore(); }
  updateTray();
}

// ── Window ────────────────────────────────────────────────────────────────────
const IS_DEV = !app.isPackaged;   // DevTools only in development

function createWindow() {
  if (mainWindow) { mainWindow.show(); mainWindow.focus(); return; }
  mainWindow = new BrowserWindow({
    width: 1100, height: 820, minWidth: 900, minHeight: 650,
    frame: false, backgroundColor: '#100507', show: false,
    icon: path.join(__dirname, 'icon.png'),
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      preload: path.join(__dirname, 'preload.js'),
      devTools: IS_DEV,                 // no DevTools in the shipped app
      spellcheck: false,
    },
  });
  mainWindow.loadFile(path.join(__dirname, 'loading.html'));
  mainWindow.once('ready-to-show', () => { mainWindow.show(); updateTray(); });

  // Block DevTools shortcuts & view-source in production
  if (!IS_DEV) {
    mainWindow.webContents.on('before-input-event', (event, input) => {
      const k = (input.key || '').toLowerCase();
      const ctrlShift = input.control && input.shift;
      if (
        k === 'f12' ||
        (ctrlShift && (k === 'i' || k === 'j' || k === 'c')) ||  // devtools/inspect
        (input.control && k === 'u')                              // view source
      ) {
        event.preventDefault();
      }
    });
    // If DevTools somehow opens, close it immediately
    mainWindow.webContents.on('devtools-opened', () => {
      mainWindow.webContents.closeDevTools();
    });
  }

  startFlask()
    .then(() => { mainWindow?.loadURL(`http://127.0.0.1:${PORT}`); updateTray(); })
    .catch(err => { log('Flask failed:', err.message); mainWindow?.loadFile(path.join(__dirname,'cx3_discord_cloner.html')); setTimeout(()=>showError(err),800); updateTray(); });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => { shell.openExternal(url); return { action: 'deny' }; });

  mainWindow.on('close', e => {
    // X button fully quits the app
    if (!isQuitting) {
      isQuitting = true;
      killFlask();
      app.quit();
    }
  });
  mainWindow.on('closed', () => { mainWindow = null; updateTray(); });
}

// ── IPC ───────────────────────────────────────────────────────────────────────
ipcMain.on('window-minimize', () => mainWindow?.minimize());
ipcMain.on('window-maximize', () => mainWindow?.isMaximized() ? mainWindow.unmaximize() : mainWindow?.maximize());
ipcMain.on('window-close', () => { isQuitting = true; killFlask(); app.quit(); });

// ── Lifecycle ─────────────────────────────────────────────────────────────────
app.commandLine.appendSwitch('disable-gpu-shader-disk-cache');
try { app.commandLine.appendSwitch('disk-cache-dir', path.join(app.getPath('userData'), 'gpucache')); } catch {}

app.whenReady().then(() => {
  log('Ready. userData:', app.getPath('userData'));
  tray = new Tray(trayIcon());
  tray.setToolTip('CX3 Server Cloner');
  tray.setContextMenu(buildMenu());
  tray.on('click', toggleWin);
  tray.on('double-click', toggleWin);
  createWindow();
});

app.on('window-all-closed', () => { killFlask(); app.quit(); });
app.on('before-quit', () => { isQuitting = true; killFlask(); });
app.on('activate', () => { if (mainWindow) { mainWindow.show(); mainWindow.focus(); } else createWindow(); });
