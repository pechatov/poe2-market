#!/usr/bin/env python3
"""Patch Exiled Exchange 2 v0.16.3 app.asar for reliable Hyprland/XWayland/Wine input & focus."""
import json
from pathlib import Path
import shutil
import struct
import sys

ASAR = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / '.local/share/exiled-exchange-2/extracted-0.16.3/resources/app.asar'
BACKUP = ASAR.with_suffix('.asar.orig')


def read_asar(path: Path):
    raw = path.read_bytes()
    pickle_hdr_size, header_size, header_str_size, json_len = struct.unpack('<IIII', raw[:16])
    header = json.loads(raw[16:16 + json_len].decode('utf-8'))
    payload_offset = 8 + header_size
    return header, raw[payload_offset:]


def collect_files(node, prefix=''):
    files = []
    for name, entry in node.get('files', {}).items():
        rel = f'{prefix}/{name}' if prefix else name
        if 'files' in entry:
            files.extend(collect_files(entry, rel))
        else:
            files.append((rel, entry))
    return files


def write_asar(path: Path, header, blobs: dict):
    # Rebuild offsets deterministically for all packed files
    new_payload = bytearray()

    def walk(node, prefix=''):
        for name, entry in node.get('files', {}).items():
            rel = f'{prefix}/{name}' if prefix else name
            if 'files' in entry:
                walk(entry, rel)
            elif entry.get('unpacked'):
                continue
            else:
                data = blobs[rel]
                entry['offset'] = str(len(new_payload))
                entry['size'] = len(data)
                if 'integrity' in entry:
                    import hashlib
                    block_size = entry['integrity'].get('blockSize', 4194304)
                    entry['integrity']['hash'] = hashlib.sha256(data).hexdigest()
                    entry['integrity']['blocks'] = [
                        hashlib.sha256(data[i:i + block_size]).hexdigest()
                        for i in range(0, len(data), block_size)
                    ] or [hashlib.sha256(b'').hexdigest()]
                new_payload.extend(data)

    walk(header)
    hdr_bytes = json.dumps(header, separators=(',', ':')).encode('utf-8')
    # Chromium Pickle alignment: 4-byte aligned string + 4-byte length prefix
    pad = (4 - (len(hdr_bytes) % 4)) % 4
    padded_hdr = hdr_bytes + (b'\x00' * pad)
    header_str_size = 4 + len(padded_hdr)
    header_size = 4 + header_str_size
    prefix = struct.pack('<IIII', 4, header_size, header_str_size, len(hdr_bytes))
    tmp = path.with_suffix('.asar.tmp')
    tmp.write_bytes(prefix + padded_hdr + bytes(new_payload))
    tmp.replace(path)


def patch_main_js(src: str) -> str:
    # 1. Patch bk() (pressKeysToCopyItemText) for Linux/XWayland/Wine 45ms hold via xdotool
    old_bk = (
        'function bk(e=[],t){let r=Gc("Ctrl + C",t).split(" + ");'
        'r=r.filter(i=>i!=="C"),process.platform!=="darwin"&&(r=r.filter(i=>!e.includes(i)));'
        'for(let i of r)Ce.uIOhook.keyToggle(Ce.UiohookKey[i],"down");'
        'Ce.uIOhook.keyTap(Ce.UiohookKey.C),'
        'setTimeout(()=>{r.reverse();for(let i of r)Ce.uIOhook.keyToggle(Ce.UiohookKey[i],"up")},10)}'
    )
    new_bk = (
        'function bk(e=[],t){'
        'if(process.platform==="linux"){'
        'let r=Gc("Ctrl + C",t).split(" + ").filter(i=>i!=="C"),'
        'm={Ctrl:"Control_R",Alt:"Alt_R",Shift:"Shift_R"},'
        'ks=r.map(i=>m[i]).filter(Boolean);'
        'if(!ks.includes("Control_R"))ks.unshift("Control_R");'
        'let a=["keyup","Control_L","keyup","Alt_L","keyup","Shift_L","keyup","d","keyup","e","sleep","0.02"];'
        'for(let k of ks)a.push("keydown",k);'
        'a.push("sleep","0.025","keydown","c","sleep","0.045","keyup","c");'
        'for(let k of [...ks].reverse())a.push("keyup",k);'
        'try{require("child_process").spawn("xdotool",a,{stdio:"ignore"}).unref();return}catch{}'
        '}'
        'let r=Gc("Ctrl + C",t).split(" + ");'
        'r=r.filter(i=>i!=="C"),process.platform!=="darwin"&&(r=r.filter(i=>!e.includes(i)));'
        'for(let i of r)Ce.uIOhook.keyToggle(Ce.UiohookKey[i],"down");'
        'Ce.uIOhook.keyTap(Ce.UiohookKey.C),'
        'setTimeout(()=>{r.reverse();for(let i of r)Ce.uIOhook.keyToggle(Ce.UiohookKey[i],"up")},10)}'
    )
    assert old_bk in src, 'Could not locate bk() in main.js'
    src = src.replace(old_bk, new_bk, 1)

    # 2. Patch p0() (typeInChat, e.g. F5 /hideout, F9 /exit) for Linux/XWayland/Wine via xdotool
    old_p0 = (
        'function p0(e,t,r){r.restoreShortly(i=>{let n=Vc.default.platform==="darwin"?[K.UiohookKey.Meta]:[K.UiohookKey.Ctrl];'
        'e.startsWith(Eo)?(e=e.slice(`${Eo} `.length),i.writeText(e),K.uIOhook.keyTap(K.UiohookKey.Enter,n)):'
        'e.endsWith(Eo)?(e=e.slice(0,-Eo.length),i.writeText(e),K.uIOhook.keyTap(K.UiohookKey.Enter,n),K.uIOhook.keyTap(K.UiohookKey.Home),K.uIOhook.keyTap(K.UiohookKey.Home),K.uIOhook.keyTap(K.UiohookKey.Delete)):'
        '(i.writeText(e),K.uIOhook.keyTap(K.UiohookKey.Enter),vk.includes(e[0])||K.uIOhook.keyTap(K.UiohookKey.A,n)),'
        'K.uIOhook.keyTap(K.UiohookKey.V,n),t&&(K.uIOhook.keyTap(K.UiohookKey.Enter),K.uIOhook.keyTap(K.UiohookKey.Enter),K.uIOhook.keyTap(K.UiohookKey.ArrowUp),K.uIOhook.keyTap(K.UiohookKey.ArrowUp),K.uIOhook.keyTap(K.UiohookKey.Escape))})}'
    )
    new_p0 = (
        'function p0(e,t,r){r.restoreShortly(i=>{'
        'if(Vc.default.platform==="linux"){'
        'let a=["sleep","0.03","key","--delay","35"];'
        'e.startsWith(Eo)?(e=e.slice(`${Eo} `.length),i.writeText(e),a.push("Control_R+Return")):'
        'e.endsWith(Eo)?(e=e.slice(0,-Eo.length),i.writeText(e),a.push("Control_R+Return","Home","Home","Delete")):'
        '(i.writeText(e),a.push("Return"),vk.includes(e[0])||a.push("Control_R+a"));'
        'a.push("Control_R+v");'
        't&&a.push("Return","Return","Up","Up","Escape");'
        'try{require("child_process").spawn("xdotool",a,{stdio:"ignore"}).unref();return}catch{}'
        '}'
        'let n=Vc.default.platform==="darwin"?[K.UiohookKey.Meta]:[K.UiohookKey.Ctrl];'
        'e.startsWith(Eo)?(e=e.slice(`${Eo} `.length),i.writeText(e),K.uIOhook.keyTap(K.UiohookKey.Enter,n)):'
        'e.endsWith(Eo)?(e=e.slice(0,-Eo.length),i.writeText(e),K.uIOhook.keyTap(K.UiohookKey.Enter,n),K.uIOhook.keyTap(K.UiohookKey.Home),K.uIOhook.keyTap(K.UiohookKey.Home),K.uIOhook.keyTap(K.UiohookKey.Delete)):'
        '(i.writeText(e),K.uIOhook.keyTap(K.UiohookKey.Enter),vk.includes(e[0])||K.uIOhook.keyTap(K.UiohookKey.A,n)),'
        'K.uIOhook.keyTap(K.UiohookKey.V,n),t&&(K.uIOhook.keyTap(K.UiohookKey.Enter),K.uIOhook.keyTap(K.UiohookKey.Enter),K.uIOhook.keyTap(K.UiohookKey.ArrowUp),K.uIOhook.keyTap(K.UiohookKey.ArrowUp),K.uIOhook.keyTap(K.UiohookKey.Escape))})}'
    )
    assert old_p0 in src, 'Could not locate p0() in main.js'
    src = src.replace(old_p0, new_p0, 1)

    # 3. Patch Yc() (stashSearch) for Linux/XWayland/Wine via xdotool
    old_yc = (
        'function Yc(e,t,r){t.restoreShortly(i=>{r.assertGameActive(),i.writeText(e),'
        'K.uIOhook.keyTap(K.UiohookKey.F,[K.UiohookKey.Ctrl]),'
        'K.uIOhook.keyTap(K.UiohookKey.V,[Vc.default.platform==="darwin"?K.UiohookKey.Meta:K.UiohookKey.Ctrl]),'
        'K.uIOhook.keyTap(K.UiohookKey.Enter)})}'
    )
    new_yc = (
        'function Yc(e,t,r){t.restoreShortly(i=>{r.assertGameActive(),i.writeText(e);'
        'if(Vc.default.platform==="linux"){'
        'try{require("child_process").spawn("xdotool",["sleep","0.04","key","--delay","35","Control_R+f","Control_R+v","Return"],{stdio:"ignore"}).unref();return}catch{}'
        '}'
        'K.uIOhook.keyTap(K.UiohookKey.F,[K.UiohookKey.Ctrl]),'
        'K.uIOhook.keyTap(K.UiohookKey.V,[Vc.default.platform==="darwin"?K.UiohookKey.Meta:K.UiohookKey.Ctrl]),'
        'K.uIOhook.keyTap(K.UiohookKey.Enter)})}'
    )
    assert old_yc in src, 'Could not locate Yc() in main.js'
    src = src.replace(old_yc, new_yc, 1)

    # 4. Patch OverlayWindow blur handling so clicking back into PoE2 restores poeWindow.isActive
    #    and re-registers globalShortcuts even when X11 _NET_ACTIVE_WINDOW did not change.
    old_win = 'this.window.webContents.on("before-input-event",this.handleExtraCommands)'
    new_win = (
        'this.window.on("blur",()=>{this.isInteractable&&(this.isInteractable=!1,this.poeWindow.isActive=!0,this.onGameActive())}),'
        'this.window.webContents.on("before-input-event",this.handleExtraCommands)'
    )
    assert old_win in src, 'Could not locate OverlayWindow setup in main.js'
    src = src.replace(old_win, new_win, 1)

    return src


def main():
    if not BACKUP.exists():
        shutil.copy2(ASAR, BACKUP)
    header, payload = read_asar(BACKUP)
    blobs = {}
    for rel, entry in collect_files(header):
        if entry.get('unpacked'):
            continue
        off = int(entry['offset'])
        sz = int(entry['size'])
        blobs[rel] = payload[off:off + sz]
    main_js = blobs['main.js'].decode('utf-8')
    patched = patch_main_js(main_js)
    blobs['main.js'] = patched.encode('utf-8')
    write_asar(ASAR, header, blobs)
    print(f'Successfully patched {ASAR} ({len(main_js)} -> {len(patched)} bytes in main.js)')


if __name__ == '__main__':
    main()
