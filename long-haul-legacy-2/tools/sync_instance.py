#!/usr/bin/env python3
"""Incremental delta-updater for Long Haul Legacy 2.0 (mobile-internet friendly).

Updates an existing Minecraft client or dedicated server folder in place:
- Runs `git pull --ff-only` (optional via --pull)
- Regenerates Heracles quests, NBT structures, and worldgen JSONs locally (~1-2s, 0 network)
- Reuses all existing JARs already inside <instance>/mods/ and assembly/mods/
- Downloads ONLY new or changed Modrinth JARs when profiles/alpha20.json changes
- Copies ONLY modified/new files from overrides/ (by SHA-256)
- Removes ONLY obsolete Long-Haul-managed files (never touches saves, options.txt, xaero, or CurseForge addons)
- Rebuilds longhaul-runtime-*.jar only if runtime-mod/src/ changed
"""
import argparse
import hashlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.parse
import urllib.request
import zipfile

R = pathlib.Path(__file__).resolve().parents[1]
REPO_ROOT = R.parent
DEFAULT_PROFILE = R / 'profiles/alpha20.json'
LOCAL_LOCK = R / 'assembly/local-lock.json'
SYNC_META = R / '.cache/sync-meta.json'
LAST_INSTANCE_FILE = R / '.cache/last_instance.txt'
RUNTIME_OUT_DIR = R / '.cache/runtime-out'

# Mods explicitly replaced in newer alpha updates (matched by exact filename prefix, never substring)
REPLACED_MOD_PREFIXES = (
    'noisium-',
    'walkietalkie-',  # old Modrinth mod; NOT walkietalkies- (CurseForge Realistic Walkie-Talkie)
    'polymorph-forge-0.49.11',  # requires beta JEI >= 15.57.0.207; replaced by 0.49.10 for JEI 15.20.0.134
    'jei-1.20.1-forge-15.3',    # JEI 15.35+ breaks EMI 1.1.24 JemiRecipeSlot (AbstractMethodError -> Error Rendering)
    'jei-1.20.1-forge-15.4',
    'jei-1.20.1-forge-15.5',
    'jei-1.20.1-forge-15.6',
    'jei-1.20.1-forge-15.7',
    'saturn-',  # redundant with ModernFix+FerriteCore; overwrites ModernFix mixins
    'does_it_tick-',  # removed in alpha19/20: entity tick throttling & Valkyrien Skies seat dismount lock
    'dynamiclights-',  # removed in alpha19: duplicates RyoamicLights and adds server light scans
    'FpsReducer2-',  # removed in alpha19: duplicates Dynamic FPS
    'recruits-',  # removed in alpha: CommandEvent NPE before ServerStarted
    'Falling leaves ',  # main menu / inventory falling leaves mod (ALTwwcC5) removed by user request
    'Falling Leaves',
)

DEDUP_MOD_PREFIXES = (
    'distanthorizons-',
    'create_hypertube-',
    'diegesis-forge-',
    'friendsandfoes-forge-',
    'nochatreports-forge-',
    'nuclearcraft-',
    'betterf3-',
    'trashslot-',
    'figura-0.',
    'figura-unchained-',
)


def _profile_modrinth_sha256(profile_data: dict) -> str:
    subset = {
        'version': profile_data.get('version'),
        'cutoff_date': profile_data.get('cutoff_date'),
        'base_lock': profile_data.get('base_lock'),
        'categories': profile_data.get('categories', {}),
        'client_only': profile_data.get('client_only', []),
        'resourcepacks': profile_data.get('resourcepacks', []),
    }
    raw = json.dumps(subset, sort_keys=True, ensure_ascii=False).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _lock_matches_profile_modrinth(lock_data: dict, profile_data: dict) -> bool:
    if not lock_data or lock_data.get('version') != profile_data.get('version'):
        return False
    cat_slugs = {s for grp in (profile_data.get('categories') or {}).values() for s in grp}
    lock_roots = set(lock_data.get('roots') or [])
    if not cat_slugs.issubset(lock_roots):
        return False
    lock_rps = set()
    for rp in (lock_data.get('resourcepacks') or []):
        if rp.get('slug'):
            lock_rps.add(rp['slug'])
        if rp.get('project_id'):
            lock_rps.add(rp['project_id'])
    for req_rp in (profile_data.get('resourcepacks') or []):
        if req_rp not in lock_rps:
            return False
    return True


def _lock_matches_profile_full(lock_data: dict, profile_data: dict) -> bool:
    if not _lock_matches_profile_modrinth(lock_data, profile_data):
        return False
    mods = lock_data.get('mods') or []
    by_pid = {m.get('project_id'): m for m in mods}
    exts = profile_data.get('external_mods') or []
    client_set = set(profile_data.get('client_only') or [])
    expected_pids = set()
    for ext in exts:
        pid = 'ext:' + ext['slug']
        expected_pids.add(pid)
        cur = by_pid.get(pid)
        if not cur:
            return False
        sf = cur.get('selected_file') or {}
        if sf.get('filename') != ext['filename'] or sf.get('url') != ext['url']:
            return False
        want_cli = bool(ext.get('client_only', False)) or ext['slug'] in client_set
        if bool(cur.get('client_only')) != want_cli:
            return False
    for m in mods:
        pid = m.get('project_id') or ''
        if pid.startswith('ext:') and pid not in expected_pids:
            return False
        if m.get('slug') in client_set and not m.get('client_only'):
            return False
    return True


def _sync_external_mods_in_lock(lock_data: dict, profile_data: dict) -> bool:
    mods = list(lock_data.get('mods') or [])
    old_by_pid = {m.get('project_id'): m for m in mods}
    exts = profile_data.get('external_mods') or []
    client_set = set(profile_data.get('client_only') or [])
    expected_pids = {'ext:' + e['slug'] for e in exts}
    changed = False

    new_mods = []
    for m in mods:
        pid = m.get('project_id') or ''
        if pid.startswith('ext:'):
            if pid not in expected_pids:
                changed = True
            continue
        if m.get('slug') in client_set and not m.get('client_only'):
            m = dict(m)
            m['client_only'] = True
            changed = True
        new_mods.append(m)

    for ext in exts:
        slug = ext['slug']
        pid = 'ext:' + slug
        old = old_by_pid.get(pid)
        old_sf = (old or {}).get('selected_file') or {}
        same_artifact = (
            old is not None
            and old_sf.get('filename') == ext['filename']
            and old_sf.get('url') == ext['url']
        )
        f_entry = {
            'filename': ext['filename'],
            'url': ext['url'],
            'primary': True,
            'size': old_sf.get('size', ext.get('size', 0)) if same_artifact else ext.get('size', 0),
            'hashes': old_sf.get('hashes', ext.get('hashes', {})) if same_artifact else ext.get('hashes', {}),
        }
        if ext.get('fallback_urls'):
            f_entry['fallback_urls'] = list(ext['fallback_urls'])
        want_cli = bool(ext.get('client_only', False)) or slug in client_set
        entry = {
            'slug': slug,
            'title': ext['title'],
            'project_id': pid,
            'version_id': ext['version'],
            'version': ext['version'],
            'source': ext.get('source', 'github'),
            'homepage': ext.get('homepage', ''),
            'license': ext.get('license', ''),
            'dependencies': [],
            'files': [f_entry],
            'selected_file': f_entry,
            'client_only': want_cli,
        }
        if old != entry:
            changed = True
        new_mods.append(entry)

    if changed:
        lock_data['mods'] = new_mods
    return changed


def _mod_version_sort_key(filename: str):
    import re
    cleaned = re.sub(r'(?i)(?:mc)?1\.20(?:\.1)?', '', filename)
    nums = [int(n) for n in re.findall(r'\d+', cleaned)]
    return (nums, filename.lower())


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sha512_file(path: pathlib.Path) -> str:
    h = hashlib.sha512()
    with path.open('rb') as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def hash_tree(root: pathlib.Path) -> str:
    h = hashlib.sha256()
    if not root.exists():
        return ''
    for p in sorted(root.rglob('*')):
        if p.is_file() and '__pycache__' not in p.parts:
            h.update(p.relative_to(root).as_posix().encode('utf-8'))
            h.update(sha256_file(p).encode('ascii'))
    return h.hexdigest()


def _fmt_elapsed(seconds: float) -> str:
    s = max(0, int(seconds))
    m, sec = divmod(s, 60)
    return f'{m:02d}:{sec:02d}'


def _is_tty() -> bool:
    try:
        return sys.stdout.isatty()
    except Exception:
        return False


class ProgressReporter:
    """Renders compact live progress bars on TTY and clean milestone lines in logs."""

    def __init__(self, label: str, total: int, step_every: int = 25):
        self.label = label
        self.total = max(1, int(total))
        self.step_every = max(1, int(step_every))
        self.start = time.monotonic()
        self.last_draw = 0.0
        self.tty = _is_tty()
        self._has_line = False

    def update(self, current: int, detail: str = ''):
        now = time.monotonic()
        done = current >= self.total
        if not done and (now - self.last_draw) < 0.12 and (current % self.step_every) != 0 and current != 1:
            return
        self.last_draw = now
        pct = min(100, int(current * 100 / self.total))
        bar_w = 22
        filled = int(bar_w * pct / 100)
        bar = '#' * filled + '-' * (bar_w - filled)
        el = _fmt_elapsed(now - self.start)
        tail = f' | {detail[:42]}' if detail else ''
        line = f'  [{bar}] {current}/{self.total} ({pct:3d}%) [{el}]{tail}'
        if self.tty:
            sys.stdout.write('\r' + line.ljust(96)[:96])
            if done:
                sys.stdout.write('\n')
            sys.stdout.flush()
            self._has_line = not done
        else:
            if done or current == 1 or (current % self.step_every) == 0:
                print(line, flush=True)

    def log(self, msg: str):
        if self._has_line:
            sys.stdout.write('\n')
            self._has_line = False
        print(msg, flush=True)

    def finish(self, summary: str = ''):
        if self._has_line:
            sys.stdout.write('\n')
            sys.stdout.flush()
            self._has_line = False
        if summary:
            print(f'  -> {self.label}: {summary} ({_fmt_elapsed(time.monotonic() - self.start)})', flush=True)


def run_step(cmd, cwd=REPO_ROOT):
    print('>', ' '.join(str(c) for c in cmd), flush=True)
    env = os.environ.copy()
    env.setdefault('PYTHONUTF8', '1')
    env.setdefault('PYTHONIOENCODING', 'utf-8')
    subprocess.run([str(c) for c in cmd], cwd=str(cwd), env=env, check=True)


def try_git_pull():
    st = subprocess.run(['git', 'status', '--porcelain'], cwd=str(REPO_ROOT), capture_output=True, text=True)
    if st.returncode != 0:
        print('! git status failed; skipping git pull.', flush=True)
        return
    if st.stdout.strip():
        print('! Working tree has local edits; skipping automatic `git pull` to protect your changes.', flush=True)
        print('  Run `git pull` manually or pass `--no-pull` when testing local quest/script edits.', flush=True)
        return
    br = subprocess.run(['git', 'rev-parse', '--abbrev-ref', 'HEAD'], cwd=str(REPO_ROOT), capture_output=True, text=True)
    branch = br.stdout.strip() or 'HEAD'
    print(f'> git pull --ff-only origin {branch}', flush=True)
    subprocess.run(['git', 'pull', '--ff-only', 'origin', branch], cwd=str(REPO_ROOT), check=True)


def forgecdn_urls(file_id: int | str, filename: str) -> list[str]:
    s = str(int(file_id))
    if len(s) <= 4:
        high, low = s, '0'
    else:
        high, low = s[:4], str(int(s[4:]))
    qname = urllib.parse.quote(filename, safe='._+-()')
    return [
        f'https://edge.forgecdn.net/files/{high}/{low}/{qname}',
        f'https://mediafilez.forgecdn.net/files/{high}/{low}/{qname}',
    ]


def _http_get_bytes(url: str, timeout: int = 45, accept: str = '*/*') -> bytes:
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) LongHaulSync/2.0',
        'Accept': accept,
        'Connection': 'close',
    }
    last_err = None
    for attempt in range(1, 3):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:
            last_err = exc
            time.sleep(1.0 * attempt)
    curl_bin = shutil.which('curl') or shutil.which('curl.exe')
    if curl_bin:
        res = subprocess.run([
            curl_bin, '-sSL', '--fail', '--retry', '2',
            '--connect-timeout', '15', '--max-time', str(timeout),
            '-A', headers['User-Agent'], '-H', f'Accept: {accept}', url,
        ], capture_output=True)
        if res.returncode == 0 and res.stdout:
            return res.stdout
    raise last_err if last_err else RuntimeError(f'HTTP fetch failed: {url}')


def is_valid_jar_bytes(data: bytes) -> bool:
    if not data or len(data) < 2048 or not data.startswith(b'PK\x03\x04'):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            return bool(names) and any(
                n == 'META-INF/mods.toml' or n.endswith('.class') or n.endswith('.json')
                for n in names
            )
    except Exception:
        return False


def _pick_cf_1201_forge_file(files: list[dict], prefer_safe: bool = False) -> tuple[int | None, str | None, str | None, list[dict]]:
    cands = []
    for f in files or []:
        if not isinstance(f, dict):
            continue
        fname = f.get('fileName') or f.get('name') or ''
        if not fname.lower().endswith('.jar'):
            continue
        versions = [str(v).lower() for v in (f.get('gameVersions') or f.get('versions') or [])]
        if '1.20.1' not in versions:
            continue
        fn_low = fname.lower()
        has_forge_tag = ('forge' in versions) or ('forge' in fn_low and 'neoforge' not in fn_low)
        has_bad_loader = ('fabric' in versions or 'quilt' in versions or 'neoforge' in versions) and ('forge' not in versions)
        if has_bad_loader or (not has_forge_tag and any(x in fn_low for x in ('fabric', 'quilt', 'neoforge'))):
            continue
        fid = f.get('id')
        if not fid:
            continue
        rel_type = int(f.get('releaseType') or (1 if str(f.get('type', '')).lower() == 'release' else 2))
        dname = str(f.get('displayName') or f.get('name') or fname)
        safe_bonus = 0 if (prefer_safe and 'safe' in dname.lower()) else 1
        cands.append((safe_bonus, rel_type, -int(fid), int(fid), fname, f.get('url'), f.get('dependencies') or []))
    if not cands:
        return None, None, None, []
    cands.sort(key=lambda x: (x[0], x[1], x[2]))
    _, _, _, fid, fname, furl, deps = cands[0]
    return fid, fname, furl, deps


def _resolve_cf_addon_download(addon: dict) -> tuple[list[str], str | None, list[int]]:
    urls: list[str] = []
    target_name = addon.get('recommended_filename')
    extra_dep_pids: list[int] = []
    if addon.get('curseforge_file_id') and target_name:
        urls.extend(forgecdn_urls(addon['curseforge_file_id'], target_name))
        return urls, target_name, extra_dep_pids

    pid = addon.get('curseforge_project_id')
    slug = addon.get('slug')
    if not slug and addon.get('url'):
        m = __import__('re').search(r'/mc-mods/([^/?#]+)', str(addon['url']))
        if m:
            slug = m.group(1)

    files_pool: list[dict] = []
    # 1) Try CFWidget metadata (provides project id + file list without API key)
    cfw_urls = []
    if pid:
        cfw_urls.append(f'https://api.cfwidget.com/{pid}')
    if slug:
        cfw_urls.append(f'https://api.cfwidget.com/minecraft/mc-mods/{slug}')
    for cu in cfw_urls:
        try:
            raw = _http_get_bytes(cu, timeout=20, accept='application/json')
            data = json.loads(raw.decode('utf-8', errors='replace'))
            if not pid and isinstance(data, dict) and data.get('id'):
                pid = int(data['id'])
            if isinstance(data, dict) and isinstance(data.get('files'), list):
                files_pool.extend(data['files'])
            if files_pool:
                break
        except Exception:
            pass

    # 2) Try CurseForge public web files API if we have project_id
    if pid:
        try:
            api_u = f'https://www.curseforge.com/api/v1/mods/{pid}/files?pageIndex=0&pageSize=40&sort=dateCreated&sortDescending=true'
            raw = _http_get_bytes(api_u, timeout=20, accept='application/json')
            payload = json.loads(raw.decode('utf-8', errors='replace'))
            if isinstance(payload, dict) and isinstance(payload.get('data'), list):
                files_pool = payload['data'] + files_pool
        except Exception:
            pass

    prefer_safe = str(addon.get('mod_id') or '').lower() == 'doomed'
    fid, fname, direct_url, deps = _pick_cf_1201_forge_file(files_pool, prefer_safe=prefer_safe)
    for d in deps:
        if isinstance(d, dict) and d.get('modId') and int(d.get('relationType', 3)) == 3:
            extra_dep_pids.append(int(d['modId']))
    if fid and fname:
        target_name = fname
        urls.extend(forgecdn_urls(fid, fname))
        if direct_url and str(direct_url).startswith('http'):
            urls.append(str(direct_url))
    return urls, target_name, extra_dep_pids


def _addon_matches_jar(addon: dict, jar_name_low: str) -> bool:
    rec = (addon.get('recommended_filename') or '').lower()
    if rec and jar_name_low == rec:
        return True
    mod_id = (addon.get('mod_id') or '').lower()
    if not mod_id:
        return False
    if mod_id == 'walkietalkies':
        return jar_name_low.startswith('walkietalkies')
    if mod_id == 'doomed':
        return jar_name_low.startswith('doomed') and 'gun' not in jar_name_low
    if mod_id == 'doomed_guns':
        return 'doomed' in jar_name_low and 'gun' in jar_name_low
    return mod_id in jar_name_low


def sync_optional_mods(instance_dir: pathlib.Path, mods_dir: pathlib.Path, mode: str, include_local: bool, server_mode: bool, dry_run: bool) -> tuple[int, int]:
    """Download/install optional CurseForge addons from optional-mods/curseforge-addons.json."""
    opt_dir = R / 'optional-mods'
    cf_path = opt_dir / 'curseforge-addons.json'
    if not cf_path.exists():
        return 0, 0

    cf = json.loads(cf_path.read_text(encoding='utf-8'))
    addons = cf.get('addons', [])
    downloaded = 0
    copied = 0

    existing_inst = list(mods_dir.glob('*.jar')) if mods_dir.exists() else []
    existing_opt = list(opt_dir.glob('*.jar')) if opt_dir.exists() else []

    if mode in ('safe', 'all'):
        print(f'== Checking optional CurseForge addons (mode={mode}) ==', flush=True)
        if mode == 'all':
            print('! WARNING: `all` includes experimental DOOMED (WIP - author warns of possible world corruption). Back up saves!', flush=True)

        selected = []
        for a in addons:
            tier = (a.get('tier') or 'safe').lower()
            side = (a.get('side') or 'client_and_server').lower()
            if server_mode and 'server' not in side:
                continue
            if mode == 'safe' and tier != 'safe':
                continue
            selected.append(a)

        discovered_dep_pids: set[int] = set()
        opt_prog = ProgressReporter('Optional addons', len(selected), step_every=1) if selected else None
        for opt_idx, addon in enumerate(selected, 1):
            name = addon.get('name') or addon.get('mod_id') or 'Addon'
            if opt_prog:
                opt_prog.update(opt_idx, name)
            if any(_addon_matches_jar(addon, p.name.lower()) for p in existing_inst):
                continue
            cached_match = next((p for p in existing_opt if _addon_matches_jar(addon, p.name.lower())), None)
            if cached_match is not None:
                if not dry_run:
                    shutil.copy2(cached_match, mods_dir / cached_match.name)
                msg = f'  + Installed cached optional mod: {cached_match.name}'
                if opt_prog:
                    opt_prog.log(msg)
                else:
                    print(msg, flush=True)
                copied += 1
                continue

            urls, target_name, dep_pids = _resolve_cf_addon_download(addon)
            for dpid in dep_pids:
                discovered_dep_pids.add(dpid)
            if not urls or not target_name:
                msg = f'! Auto-resolve unavailable for {name}. Download Forge 1.20.1 JAR manually -> {addon.get("url")}\n  Drop it into: {opt_dir}  (or {mods_dir})'
                if opt_prog:
                    opt_prog.log(msg)
                else:
                    print(msg, flush=True)
                continue

            if dry_run:
                msg = f'  [dry-run] Would download {target_name} from {urls[0]}'
                if opt_prog:
                    opt_prog.log(msg)
                else:
                    print(msg, flush=True)
                continue

            jar_bytes = None
            for u in urls:
                try:
                    data = _http_get_bytes(u, timeout=60)
                    if is_valid_jar_bytes(data):
                        jar_bytes = data
                        break
                except Exception:
                    continue

            if not jar_bytes:
                msg = f'! Could not download {name} automatically (Cloudflare/CDN blocked). Manual URL: {addon.get("url")}\n  Drop JAR into: {opt_dir}  (or {mods_dir})'
                if opt_prog:
                    opt_prog.log(msg)
                else:
                    print(msg, flush=True)
                continue

            opt_dir.mkdir(parents=True, exist_ok=True)
            opt_file = opt_dir / target_name
            opt_file.write_bytes(jar_bytes)
            shutil.copy2(opt_file, mods_dir / target_name)
            existing_opt.append(opt_file)
            existing_inst.append(mods_dir / target_name)
            downloaded += 1
            copied += 1
            msg = f'  + Downloaded & installed optional mod: {target_name} ({len(jar_bytes) / 1024:.1f} KB)'
            if opt_prog:
                opt_prog.log(msg)
            else:
                print(msg, flush=True)

        if opt_prog:
            opt_prog.finish(f'{len(selected)} checked, {downloaded} downloaded, {copied} installed')

        # If DOOMED reported required dependency project IDs not covered by name, try fetching them too
        known_pids = {int(a['curseforge_project_id']) for a in addons if a.get('curseforge_project_id')}
        for extra_pid in sorted(discovered_dep_pids - known_pids):
            dep_addon = {'name': f'CurseForge Dependency #{extra_pid}', 'curseforge_project_id': extra_pid}
            urls, target_name, _ = _resolve_cf_addon_download(dep_addon)
            if urls and target_name and not (mods_dir / target_name).exists() and not dry_run:
                for u in urls:
                    try:
                        data = _http_get_bytes(u, timeout=60)
                        if is_valid_jar_bytes(data):
                            opt_dir.mkdir(parents=True, exist_ok=True)
                            (opt_dir / target_name).write_bytes(data)
                            shutil.copy2(opt_dir / target_name, mods_dir / target_name)
                            downloaded += 1
                            copied += 1
                            print(f'  + Downloaded & installed companion dependency: {target_name}', flush=True)
                            break
                    except Exception:
                        continue

    if include_local and opt_dir.exists():
        for opt_jar in sorted(opt_dir.glob('*.jar')):
            dst = mods_dir / opt_jar.name
            if not dst.exists() or dst.stat().st_size != opt_jar.stat().st_size:
                if not dry_run:
                    shutil.copy2(opt_jar, dst)
                copied += 1
                print(f'  + Copied local optional JAR: {opt_jar.name}', flush=True)

    return downloaded, copied


def quarantine_corrupt_toml_configs(instance_dir: pathlib.Path, dry_run: bool) -> list[str]:
    """Detect empty, NUL-filled, or truncated .toml configs left by prior crashes/OOMs.
    A corrupt config (such as Obscuria/aquamirae-client.toml) aborts Forge ConfigTracker,
    which prevents mods from registering registries and crashes CreateWorldScreen.
    """
    cfg_dir = instance_dir / 'config'
    if not cfg_dir.exists():
        return []
    quarantined: list[str] = []
    for p in sorted(cfg_dir.rglob('*.toml')):
        if not p.is_file():
            continue
        try:
            raw = p.read_bytes()
        except Exception:
            continue
        is_corrupt = False
        if not raw.strip() or b'\x00' in raw:
            is_corrupt = True
        else:
            try:
                txt = raw.decode('utf-8')
                tomllib.loads(txt)
            except UnicodeDecodeError:
                is_corrupt = True
            except tomllib.TOMLDecodeError:
                # Only quarantine files that look genuinely truncated/broken (e.g. unclosed header/key)
                stripped = txt.rstrip()
                last_line = stripped.splitlines()[-1].strip() if stripped else ''
                if not stripped or last_line.endswith(('=', '.', '[', '"', "'", '\\')) or ('=' not in stripped and '[' not in stripped):
                    is_corrupt = True
        if is_corrupt:
            rel = p.relative_to(instance_dir).as_posix()
            quarantined.append(rel)
            if not dry_run:
                backup = p.with_name(p.name + '.corrupt')
                if backup.exists():
                    backup.unlink()
                p.rename(backup)
            print(f'! Quarantined corrupt config: {rel} -> {p.name}.corrupt (Forge will regenerate defaults)', flush=True)
    return quarantined


def detect_libs_dir(instance_dir: pathlib.Path, explicit_libs: str | None) -> pathlib.Path | None:
    candidates = []
    if explicit_libs:
        candidates.append(pathlib.Path(explicit_libs))
    candidates.extend([
        R / 'server-test/libraries',
        instance_dir.parent.parent / 'libraries',  # Standard TLauncher / Vanilla / Prism layout
        instance_dir.parent / 'libraries',
        instance_dir / 'libraries',
    ])
    for cand in candidates:
        if cand.exists() and any(cand.rglob('*-srg.jar')) and any(cand.rglob('mixin-*.jar')):
            return cand
    return None


def resolve_instance_dir(arg_instance: str | None) -> pathlib.Path:
    if arg_instance:
        p = pathlib.Path(arg_instance).expanduser().resolve()
        LAST_INSTANCE_FILE.parent.mkdir(parents=True, exist_ok=True)
        LAST_INSTANCE_FILE.write_text(str(p), encoding='utf-8')
        return p
    if LAST_INSTANCE_FILE.exists():
        saved = LAST_INSTANCE_FILE.read_text(encoding='utf-8').strip()
        if saved:
            return pathlib.Path(saved)
    raise SystemExit(
        'Specify --instance "<path-to-minecraft-instance>" on first run (saved automatically for future runs).\n'
        'Example (Windows): python long-haul-legacy-2/tools/sync_instance.py --instance "D:\\Minecraft\\game\\home\\Long-Haul 1.20.1-forge-47.4.10"'
    )


def main():
    ap = argparse.ArgumentParser(description='Delta-sync Long Haul Legacy 2.0 into an existing Minecraft instance.')
    ap.add_argument('--instance', default=None, help='Path to Minecraft instance folder (e.g. .../Long-Haul 1.20.1-forge-47.4.10)')
    ap.add_argument('--profile', default=str(DEFAULT_PROFILE), help='Profile JSON (default: profiles/alpha20.json)')
    ap.add_argument('--pull', action='store_true', help='Run `git pull --ff-only` before syncing')
    ap.add_argument('--no-regen', action='store_true', help='Skip regenerating quests/structures/worldgen')
    ap.add_argument('--check-mods', action='store_true', help='Force Modrinth lock check even if profile JSON is unchanged')
    ap.add_argument('--skip-mods', action='store_true', help='Skip Modrinth/mod/resourcepack sync and update only runtime + overrides')
    ap.add_argument('--server', action='store_true', help='Server mode: skip client_only mods and resourcepacks')
    ap.add_argument('--libs-dir', default=None, help='Explicit Forge 47.4.10 libraries directory for rebuilding longhaul-runtime')
    ap.add_argument('--force-runtime', action='store_true', help='Force rebuilding longhaul-runtime-*.jar')
    ap.add_argument('--download-optional', nargs='?', const='safe', choices=['safe', 'all', 'none'], default=None,
                    help='Download optional CurseForge mods into optional-mods/ and copy into instance mods/ (safe = Walkie-Talkie+ToniCore+Furry; all = also experimental DOOMED)')
    ap.add_argument('--with-optional', action='store_true', help='Alias for --download-optional safe')
    ap.add_argument('--with-all-optional', action='store_true', help='Alias for --download-optional all')
    ap.add_argument('--include-optional-mods', action='store_true', help='Copy already downloaded JARs from optional-mods/ into instance mods/')
    ap.add_argument('--reset-keys', action='store_true', help='Remove old key_* lines from options.txt (with options.txt.bak backup) so DefaultOptions applies keybindings.txt on next launch')
    ap.add_argument('--dry-run', action='store_true', help='Show what would change without modifying instance files')
    args = ap.parse_args()

    sync_start = time.monotonic()
    instance_dir = resolve_instance_dir(args.instance)
    if not instance_dir.exists():
        raise SystemExit(f'Instance directory does not exist: {instance_dir}')
    profile_path = pathlib.Path(args.profile).resolve()

    if args.pull:
        try_git_pull()

    print('\n[1/7] Generating local structures, worldgen & quests...', flush=True)
    if not args.no_regen:
        run_step([sys.executable, str(R / 'tools/generate_structures.py')])
        run_step([sys.executable, str(R / 'tools/generate_worldgen.py')])
        run_step([sys.executable, str(R / 'tools/generate_alpha_quests.py')])
    else:
        print('  -> Skipped (--no-regen)', flush=True)

    print('\n[2/7] Checking lock & resolving mod dependencies...', flush=True)

    sync_meta = {}
    if SYNC_META.exists():
        try:
            sync_meta = json.loads(SYNC_META.read_text(encoding='utf-8'))
        except Exception:
            sync_meta = {}

    profile_data = json.loads(profile_path.read_text(encoding='utf-8'))
    profile_sha = sha256_file(profile_path)
    profile_modrinth_sha = _profile_modrinth_sha256(profile_data)
    repo_lock = R / 'assembly/lock.json'
    repo_lock_sha = sha256_file(repo_lock) if repo_lock.exists() else ''
    repo_lock_data = None
    if repo_lock.exists():
        try:
            repo_lock_data = json.loads(repo_lock.read_text(encoding='utf-8'))
        except Exception:
            repo_lock_data = None
    local_lock_data = None
    if LOCAL_LOCK.exists():
        try:
            local_lock_data = json.loads(LOCAL_LOCK.read_text(encoding='utf-8'))
        except Exception:
            local_lock_data = None

    # Prefer the pre-resolved repository assembly/lock.json only when it actually
    # matches the active profile (same version, Modrinth roots, resourcepacks, and external_mods).
    # If only external_mods / client_only changed on an existing local-lock.json, patch
    # local-lock.json in-place with 0 Modrinth API queries so --from-lock fetches only new GitHub JARs.
    using_default_profile = (profile_path == DEFAULT_PROFILE.resolve())
    repo_lock_matches = bool(repo_lock_data and using_default_profile and _lock_matches_profile_full(repo_lock_data, profile_data))
    repo_lock_changed = bool(repo_lock_sha and sync_meta.get('repo_lock_sha256') != repo_lock_sha)
    if not args.skip_mods and not args.check_mods and repo_lock_matches:
        if not LOCAL_LOCK.exists() or repo_lock_changed or not _lock_matches_profile_full(local_lock_data or {}, profile_data):
            if not args.dry_run:
                LOCAL_LOCK.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(repo_lock, LOCAL_LOCK)
                sync_meta['profile_sha256'] = profile_sha
                sync_meta['profile_modrinth_sha256'] = profile_modrinth_sha
                sync_meta['profile_path'] = str(profile_path)
                sync_meta['repo_lock_sha256'] = repo_lock_sha
                SYNC_META.parent.mkdir(parents=True, exist_ok=True)
                SYNC_META.write_text(json.dumps(sync_meta, indent=2) + '\n', encoding='utf-8')
            local_lock_data = repo_lock_data
            print('== Using repository assembly/lock.json (0 Modrinth API queries) ==', flush=True)

    patched_external_only = False
    if not args.skip_mods and not args.check_mods and not repo_lock_matches and local_lock_data:
        modrinth_same = (
            (sync_meta.get('profile_modrinth_sha256') == profile_modrinth_sha and sync_meta.get('profile_path') == str(profile_path))
            or _lock_matches_profile_modrinth(local_lock_data, profile_data)
        )
        if modrinth_same and not _lock_matches_profile_full(local_lock_data, profile_data):
            if _sync_external_mods_in_lock(local_lock_data, profile_data):
                patched_external_only = True
                if not args.dry_run:
                    LOCAL_LOCK.parent.mkdir(parents=True, exist_ok=True)
                    LOCAL_LOCK.write_text(json.dumps(local_lock_data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
                    sync_meta['profile_sha256'] = profile_sha
                    sync_meta['profile_modrinth_sha256'] = profile_modrinth_sha
                    sync_meta['profile_path'] = str(profile_path)
                    SYNC_META.parent.mkdir(parents=True, exist_ok=True)
                    SYNC_META.write_text(json.dumps(sync_meta, indent=2) + '\n', encoding='utf-8')
                print('== Synced external_mods into local-lock.json (0 Modrinth API queries) ==', flush=True)

    need_assemble = (
        not args.skip_mods
        and not patched_external_only
        and (
            args.check_mods
            or not (local_lock_data or repo_lock_matches)
            or (
                not repo_lock_matches
                and (
                    not _lock_matches_profile_full(local_lock_data or {}, profile_data)
                    or (
                        sync_meta.get('profile_modrinth_sha256') not in (None, profile_modrinth_sha)
                        and not _lock_matches_profile_modrinth(local_lock_data or {}, profile_data)
                    )
                    or sync_meta.get('profile_path') != str(profile_path)
                )
            )
        )
    )

    if args.skip_mods:
        print('== Skipping mod/resourcepack sync (--skip-mods): updating runtime + overrides only ==', flush=True)
    elif need_assemble:
        print('== Resolving & downloading ONLY missing/updated mods ==', flush=True)
        cmd = [
            sys.executable,
            str(R / 'tools/assemble_alpha.py'),
            '--profile', str(profile_path),
            '--lock-out', str(LOCAL_LOCK),
            '--seed-mods-dir', str(instance_dir / 'mods'),
            '--seed-rp-dir', str(instance_dir / 'resourcepacks'),
        ]
        run_step(cmd)
        sync_meta['profile_sha256'] = profile_sha
        sync_meta['profile_modrinth_sha256'] = profile_modrinth_sha
        sync_meta['profile_path'] = str(profile_path)
        if repo_lock_sha:
            sync_meta['repo_lock_sha256'] = repo_lock_sha
        SYNC_META.parent.mkdir(parents=True, exist_ok=True)
        SYNC_META.write_text(json.dumps(sync_meta, indent=2) + '\n', encoding='utf-8')
    else:
        print('== Mod lock up to date: skipping Modrinth API queries ==', flush=True)

    if repo_lock_matches and not LOCAL_LOCK.exists():
        lock_path = repo_lock
        lock = repo_lock_data or {}
    elif patched_external_only and local_lock_data is not None:
        lock_path = LOCAL_LOCK
        lock = local_lock_data
    else:
        lock_path = LOCAL_LOCK if LOCAL_LOCK.exists() else repo_lock
        lock = json.loads(lock_path.read_text(encoding='utf-8')) if lock_path.exists() else {}

    state_file = instance_dir / '.longhaul-sync-state.json'
    state = {'managed_mods': [], 'managed_resourcepacks': [], 'managed_overrides': []}
    if state_file.exists():
        try:
            state = json.loads(state_file.read_text(encoding='utf-8'))
        except Exception:
            pass

    mods_dir = instance_dir / 'mods'
    rp_dir = instance_dir / 'resourcepacks'
    if not args.dry_run:
        mods_dir.mkdir(parents=True, exist_ok=True)
        if not args.server:
            rp_dir.mkdir(parents=True, exist_ok=True)

    # 1. Sync mods from lock
    print('\n[3/7] Syncing mods & resourcepacks into instance...', flush=True)
    desired_mods = {}
    copied_mods = 0
    copied_mod_bytes = 0
    removed_mods = 0
    if not args.skip_mods:
        for mod in lock.get('mods', []):
            if args.server and mod.get('client_only'):
                continue
            f = mod['selected_file']
            desired_mods[f['filename']] = f

        missing_local_cache = []
        mod_items = list(desired_mods.items())
        mod_prog = ProgressReporter('Mods verified/synced', len(mod_items), step_every=40)
        for m_idx, (fname, fmeta) in enumerate(mod_items, 1):
            mod_prog.update(m_idx, fname)
            dst = mods_dir / fname
            expected_sha512 = (fmeta.get('hashes') or {}).get('sha512')
            expected_size = fmeta.get('size')
            up_to_date = False
            if dst.exists():
                if expected_size and dst.stat().st_size == expected_size:
                    if not expected_sha512 or sha512_file(dst) == expected_sha512:
                        up_to_date = True
            if up_to_date:
                continue
            src = R / 'assembly/mods' / fname
            if not src.exists():
                missing_local_cache.append(fname)
                continue
            if not args.dry_run:
                shutil.copy2(src, dst)
            copied_mods += 1
            copied_mod_bytes += src.stat().st_size
        mod_prog.finish(f'{len(mod_items)} checked, {copied_mods} updated')

        if missing_local_cache:
            print(f'! {len(missing_local_cache)} mod(s) missing from assembly/mods/ cache. Downloading missing via --from-lock...', flush=True)
            if not args.dry_run:
                run_step([
                    sys.executable, str(R / 'tools/assemble_alpha.py'),
                    '--from-lock', '--lock-in', str(lock_path), '--lock-out', str(LOCAL_LOCK),
                    '--seed-mods-dir', str(mods_dir), '--seed-rp-dir', str(rp_dir),
                ])
                for fname in missing_local_cache:
                    src = R / 'assembly/mods' / fname
                    if src.exists():
                        shutil.copy2(src, mods_dir / fname)
                        copied_mods += 1
                        copied_mod_bytes += src.stat().st_size

        prev_managed_mods = set(state.get('managed_mods', []))
        for existing in sorted(mods_dir.glob('*.jar')):
            name = existing.name
            if name in desired_mods or name.startswith('longhaul-runtime-'):
                continue
            is_obsolete_managed = name in prev_managed_mods
            is_replaced = any(name.startswith(pref) for pref in REPLACED_MOD_PREFIXES)
            if is_obsolete_managed or is_replaced:
                print(f'  - Removing obsolete mod: {name}', flush=True)
                if not args.dry_run:
                    existing.unlink()
                removed_mods += 1
    else:
        for old_m in state.get('managed_mods', []):
            desired_mods[old_m] = {}

    # 2. Sync resourcepacks (client only)
    copied_rps = 0
    desired_rps = set()
    if not args.server and not args.skip_mods:
        for rp in lock.get('resourcepacks', []):
            fname = rp['selected_file']['filename']
            desired_rps.add(fname)
            dst = rp_dir / fname
            expected_sha512 = (rp['selected_file'].get('hashes') or {}).get('sha512')
            expected_size = rp['selected_file'].get('size')
            if dst.exists() and (not expected_size or dst.stat().st_size == expected_size):
                if not expected_sha512 or sha512_file(dst) == expected_sha512:
                    continue
            src = R / 'assembly/resourcepacks' / fname
            if src.exists():
                if not args.dry_run:
                    shutil.copy2(src, dst)
                copied_rps += 1
    elif args.skip_mods:
        desired_rps = set(state.get('managed_resourcepacks', []))

    # Always clean known replaced/conflicting mods and duplicate version JARs in mods/
    all_mod_jars = sorted(mods_dir.glob('*.jar'))
    for existing in all_mod_jars:
        name = existing.name
        if name in desired_mods or name.startswith('longhaul-runtime-'):
            continue
        if any(name.startswith(pref) for pref in REPLACED_MOD_PREFIXES):
            print(f'  - Removing replaced/conflicting mod: {name}', flush=True)
            if not args.dry_run:
                existing.unlink()
            removed_mods += 1

    for pref in DEDUP_MOD_PREFIXES:
        matches = sorted(
            [p for p in mods_dir.glob('*.jar') if p.exists() and p.name.lower().startswith(pref)],
            key=lambda p: (p.name in desired_mods, _mod_version_sort_key(p.name)),
        )
        if len(matches) > 1:
            for old_dup in matches[:-1]:
                print(f'  - Removing duplicate mod JAR ({pref}*): {old_dup.name} (keeping {matches[-1].name})', flush=True)
                if not args.dry_run:
                    old_dup.unlink()
                removed_mods += 1

    # 3. Build/sync longhaul-runtime-*.jar incrementally
    print('\n[4/7] Checking & building longhaul-runtime JAR...', flush=True)
    rt_src_hash = hash_tree(R / 'runtime-mod/src') + ':' + sha256_file(R / 'tools/build_runtime.py')
    existing_rt = sorted(mods_dir.glob('longhaul-runtime-*.jar'))
    cached_rt = sorted(RUNTIME_OUT_DIR.glob('longhaul-runtime-*.jar')) if RUNTIME_OUT_DIR.exists() else []
    need_rt_build = (
        args.force_runtime
        or sync_meta.get('runtime_src_hash') != rt_src_hash
        or not cached_rt
    )
    rt_jar_to_install = cached_rt[-1] if cached_rt else None
    if need_rt_build and not args.dry_run:
        libs_dir = detect_libs_dir(instance_dir, args.libs_dir)
        if libs_dir:
            print(f'== Building longhaul-runtime using Forge libraries: {libs_dir} ==', flush=True)
            RUNTIME_OUT_DIR.mkdir(parents=True, exist_ok=True)
            run_step([
                sys.executable, str(R / 'tools/build_runtime.py'),
                '--libs-dir', str(libs_dir),
                '--mods-dir', str(mods_dir),
                '--out-dir', str(RUNTIME_OUT_DIR),
            ])
            cached_rt = sorted(RUNTIME_OUT_DIR.glob('longhaul-runtime-*.jar'))
            if cached_rt:
                rt_jar_to_install = cached_rt[-1]
                sync_meta['runtime_src_hash'] = rt_src_hash
                SYNC_META.parent.mkdir(parents=True, exist_ok=True)
                SYNC_META.write_text(json.dumps(sync_meta, indent=2) + '\n', encoding='utf-8')
        else:
            print('! Forge libraries not found locally; falling back to repository overrides/mods/longhaul-runtime-*.jar', flush=True)

    if rt_jar_to_install is None:
        fallback_rt = sorted((R / 'overrides/mods').glob('longhaul-runtime-*.jar'))
        if fallback_rt:
            rt_jar_to_install = fallback_rt[-1]

    copied_rt = False
    if rt_jar_to_install and rt_jar_to_install.exists():
        dst_rt = mods_dir / rt_jar_to_install.name
        if not dst_rt.exists() or sha256_file(dst_rt) != sha256_file(rt_jar_to_install):
            if not args.dry_run:
                for old_rt in existing_rt:
                    if old_rt.name != rt_jar_to_install.name:
                        old_rt.unlink()
                shutil.copy2(rt_jar_to_install, dst_rt)
            copied_rt = True

    # 4. Delta-sync overrides/ (configs, kubejs, heracles quests, defaultconfigs, etc.)
    print('\n[5/7] Delta-syncing configs, scripts & quests (overrides/)...', flush=True)
    SEED_IF_MISSING_OVERRIDES = {
        'config/xaerominimap.txt',
        'config/xaeroworldmap.txt',
    }
    overrides_root = R / 'overrides'
    override_files = [
        p for p in sorted(overrides_root.rglob('*'))
        if p.is_file()
        and not p.relative_to(overrides_root).as_posix().startswith('mods/longhaul-runtime-')
        and '99_integration' not in p.name
        and p.suffix not in {'.log', '.dat'}
    ]
    desired_overrides = set()
    copied_overrides = 0
    copied_override_bytes = 0
    ovr_prog = ProgressReporter('Overrides delta-synced', len(override_files), step_every=400)
    for o_idx, src in enumerate(override_files, 1):
        rel = src.relative_to(overrides_root).as_posix()
        ovr_prog.update(o_idx, rel)
        desired_overrides.add(rel)
        dst = instance_dir / rel
        if rel in SEED_IF_MISSING_OVERRIDES and dst.exists():
            continue
        if dst.exists() and dst.stat().st_size == src.stat().st_size and sha256_file(dst) == sha256_file(src):
            continue
        if not args.dry_run:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        copied_overrides += 1
        copied_override_bytes += src.stat().st_size
    ovr_prog.finish(f'{len(override_files)} scanned, {copied_overrides} updated')

    removed_overrides = 0
    for old_rel in sorted(set(state.get('managed_overrides', [])) - desired_overrides):
        old_dst = instance_dir / old_rel
        if old_dst.exists() and old_dst.is_file():
            if not args.dry_run:
                old_dst.unlink()
            removed_overrides += 1

    # Sync ReactiveMusic default songpack config if missing (never overwrite user choice)
    rm_cfg = instance_dir / 'config/ReactiveMusic.json5'
    if not args.server and not rm_cfg.exists():
        songpack = next((rp.get('songpack_name') for rp in lock.get('resourcepacks', []) if rp.get('songpack_name')), None)
        if songpack and not args.dry_run:
            rm_cfg.parent.mkdir(parents=True, exist_ok=True)
            rm_cfg.write_text(json.dumps({'loadedUserSongpack': songpack}, indent=2) + '\n', encoding='utf-8')

    # Optional: reset key_* entries in options.txt so DefaultOptions reapplies keybindings.txt
    reset_keys_count = 0
    options_txt = instance_dir / 'options.txt'
    if args.reset_keys and not args.server and options_txt.exists():
        orig_lines = options_txt.read_text(encoding='utf-8', errors='replace').splitlines(keepends=True)
        kept_lines = [ln for ln in orig_lines if not ln.startswith('key_')]
        reset_keys_count = len(orig_lines) - len(kept_lines)
        if reset_keys_count > 0 and not args.dry_run:
            shutil.copy2(options_txt, instance_dir / 'options.txt.bak')
            options_txt.write_text(''.join(kept_lines), encoding='utf-8')

    if not args.dry_run:
        state_file.write_text(json.dumps({
            'version': lock.get('version'),
            'managed_mods': sorted(desired_mods.keys()),
            'managed_resourcepacks': sorted(desired_rps),
            'managed_overrides': sorted(desired_overrides),
        }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')

    # Resolve optional CurseForge download mode
    opt_mode = args.download_optional
    if args.with_all_optional:
        opt_mode = 'all'
    elif args.with_optional and opt_mode is None:
        opt_mode = 'safe'
    if opt_mode is None:
        if not args.dry_run and not args.server and not args.skip_mods and sys.stdin.isatty():
            try:
                ans = input(
                    'Download optional CurseForge mods? [N] No (Enter) / [S] Safe (Walkie-Talkie+ToniCore+Furry) / [A] All (incl. DOOMED): '
                ).strip().lower()
            except EOFError:
                ans = ''
            if ans in ('s', 'safe'):
                opt_mode = 'safe'
            elif ans in ('a', 'all'):
                opt_mode = 'all'
            else:
                opt_mode = 'none'
        else:
            opt_mode = 'none'

    # 4b. Optional CurseForge addons (download/cache in optional-mods/ and copy to mods/)
    print('\n[6/7] Processing optional CurseForge addons...', flush=True)
    opt_downloaded, opt_copied = sync_optional_mods(
        instance_dir, mods_dir, opt_mode, args.include_optional_mods, args.server, args.dry_run
    )

    # 4c. Quarantine empty/NUL/truncated .toml configs left by prior crashes
    print('\n[7/7] Verifying TOML configs & finalizing sync...', flush=True)
    corrupt_tomls = quarantine_corrupt_toml_configs(instance_dir, args.dry_run)

    # Check remaining missing CurseForge optional addons (quiet hint only for missing required deps unless mode=none)
    cf_path = R / 'optional-mods/curseforge-addons.json'
    if cf_path.exists() and not args.server:
        try:
            cf = json.loads(cf_path.read_text(encoding='utf-8'))
            present_names = [p.name.lower() for p in mods_dir.glob('*.jar')]
            for addon in cf.get('addons', []):
                mod_id = (addon.get('mod_id') or '').lower()
                name = addon.get('name') or addon.get('title') or mod_id or 'Addon'
                req_by = (addon.get('required_by') or '').lower()
                if mod_id and not any(_addon_matches_jar(addon, n) for n in present_names):
                    if req_by and any(req_by in n for n in present_names):
                        print(f"! REQUIRED dependency missing for {req_by}: {name} ({mod_id}) -> {addon['url']}", flush=True)
                    elif not req_by and opt_mode == 'none':
                        flag_hint = '--with-all-optional' if (addon.get('tier') or 'safe') == 'experimental' else '--with-optional'
                        print(f"! Optional CurseForge addon not installed: {name} -> {addon['url']}  (pass {flag_hint})", flush=True)
        except Exception:
            pass

    mb_mods = copied_mod_bytes / (1024 * 1024)
    kb_ovr = copied_override_bytes / 1024
    print(f'\n=== Delta Sync Complete ({_fmt_elapsed(time.monotonic() - sync_start)}) ===')
    print(f'Instance:          {instance_dir}')
    print(f'Mods updated:      {copied_mods} ({mb_mods:.2f} MB), removed obsolete: {removed_mods}')
    print(f'Optional addons:   {opt_downloaded} downloaded, {opt_copied} installed')
    print(f'Resourcepacks:     {copied_rps} updated')
    print(f'Runtime JAR:       {"updated" if copied_rt else "up to date"}')
    print(f'Overrides updated: {copied_overrides} ({kb_ovr:.1f} KB), removed obsolete: {removed_overrides}')
    if corrupt_tomls:
        print(f'Configs repaired:  {len(corrupt_tomls)} corrupt .toml quarantined')
    if args.reset_keys:
        print(f'Keys reset:        {reset_keys_count} key_* entries cleared from options.txt (backup: options.txt.bak)')
    if args.dry_run:
        print('(DRY RUN: no files were modified)')


if __name__ == '__main__':
    main()
