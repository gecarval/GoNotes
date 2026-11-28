#!/usr/bin/env python3
"""Regenerate the docs/ site: cheatsheet, examples gallery and example pages.

Usage (from the repository root):

    python3 docs/_tools/build.py                 # sources come from docs/examples/*.html
    python3 docs/_tools/build.py --src DIR       # sources come from DIR/<name>/main.go
    python3 docs/_tools/build.py --no-shots      # keep the existing thumbnails

What it does:
  1. Runs `go doc -all` for bubbletea, bubbles and lipgloss (versions from go.mod)
     and builds the cheatsheet from every exported function.
  2. Copies every example into a temporary Go module (outside the repo), runs
     `go vet`, then captures each program's View() with a small driver
     (Init -> WindowSizeMsg -> scripted keys) and converts the ANSI to HTML.
  3. Writes cheatsheet.html, examples.html, examples/<name>.html and index.html.

No .go file is ever written inside the repository: example code lives in the
HTML pages (<script id="rawsrc">) and in the temporary module while building.
Needs: go, python3. docs/common/main.css and examples.js are hand-written.
"""
import argparse, glob, html, json, os, re, shutil, subprocess, sys, tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
DOCS = os.path.join(ROOT, 'docs')

# ----------------------------------------------------------------------------
# versions (from go.mod / go list)
# ----------------------------------------------------------------------------
def go(*args, cwd=ROOT, env=None, timeout=600):
    return subprocess.run(['go', *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


def versions():
    out = go('list', '-m', 'charm.land/bubbletea/v2', 'charm.land/bubbles/v2', 'charm.land/lipgloss/v2').stdout.split('\n')
    v = {}
    for line in out:
        if line.strip():
            path, ver = line.split()
            v[path.split('/')[1]] = ver
    return v


# ----------------------------------------------------------------------------
# ANSI -> HTML
# ----------------------------------------------------------------------------
BASE16 = ['#000000', '#cd3131', '#0dbc79', '#e5e510', '#2472c8', '#bc3fbc', '#11a8cd', '#e5e5e5',
          '#666666', '#f14c4c', '#23d18b', '#f5f543', '#3b8eea', '#d670d6', '#29b8db', '#ffffff']
TERM_FG, TERM_BG = '#d0d0d0', '#1e1e1e'


def c256(n):
    if n < 16:
        return BASE16[n]
    if n < 232:
        n -= 16
        lv = [0, 95, 135, 175, 215, 255]
        return '#%02x%02x%02x' % (lv[n // 36], lv[(n // 6) % 6], lv[n % 6])
    g = 8 + (n - 232) * 10
    return '#%02x%02x%02x' % (g, g, g)


def ansi_to_html(s):
    s = re.sub(r'\x1b\][^\x07\x1b]*(\x07|\x1b\\)', '', s)
    out, st = [], {}

    def style():
        fg, bg = st.get('fg'), st.get('bg')
        if st.get('rev'):
            fg, bg = (bg or TERM_BG), (fg or TERM_FG)
        css = []
        if fg: css.append('color:' + fg)
        if bg: css.append('background:' + bg)
        if st.get('b'): css.append('font-weight:bold')
        if st.get('f'): css.append('opacity:.55')
        if st.get('i'): css.append('font-style:italic')
        deco = [d for d, k in (('underline', 'u'), ('line-through', 's')) if st.get(k)]
        if deco: css.append('text-decoration:' + ' '.join(deco))
        return ';'.join(css)

    def sgr(params):
        ps = [p.split(':')[0] for p in params.split(';')] if params else ['0']
        i = 0
        while i < len(ps):
            p = int(ps[i] or 0)
            if p == 0: st.clear()
            elif p == 1: st['b'] = 1
            elif p == 2: st['f'] = 1
            elif p == 3: st['i'] = 1
            elif p == 4: st['u'] = 1
            elif p == 7: st['rev'] = 1
            elif p == 9: st['s'] = 1
            elif p == 22: st.pop('b', None); st.pop('f', None)
            elif p == 23: st.pop('i', None)
            elif p == 24: st.pop('u', None)
            elif p == 27: st.pop('rev', None)
            elif p == 29: st.pop('s', None)
            elif 30 <= p <= 37: st['fg'] = BASE16[p - 30]
            elif 90 <= p <= 97: st['fg'] = BASE16[p - 90 + 8]
            elif 40 <= p <= 47: st['bg'] = BASE16[p - 40]
            elif 100 <= p <= 107: st['bg'] = BASE16[p - 100 + 8]
            elif p == 39: st.pop('fg', None)
            elif p == 49: st.pop('bg', None)
            elif p in (38, 48, 58):
                key = {38: 'fg', 48: 'bg', 58: None}[p]
                if i + 1 < len(ps) and ps[i + 1] == '5':
                    if key: st[key] = c256(int(ps[i + 2]))
                    i += 2
                elif i + 1 < len(ps) and ps[i + 1] == '2':
                    if key: st[key] = '#%02x%02x%02x' % tuple(int(x or 0) for x in ps[i + 2:i + 5])
                    i += 4
            i += 1

    def emit(text):
        if text:
            css, t = style(), html.escape(text)
            out.append('<span style="%s">%s</span>' % (css, t) if css else t)

    pos = 0
    for m in re.finditer(r'\x1b\[([0-9;:?<>=]*)([A-Za-z])', s):
        emit(s[pos:m.start()])
        if m.group(2) == 'm':
            sgr(m.group(1))
        pos = m.end()
    emit(s[pos:])
    return ''.join(out).rstrip('\n')


# ----------------------------------------------------------------------------
# Go syntax highlighting (static spans, colors come from main.css)
# ----------------------------------------------------------------------------
KW = set('break case chan const continue default defer else fallthrough for func go goto if import '
         'interface map package range return select struct switch type var'.split())
BUILTIN = set('bool byte complex64 complex128 error float32 float64 int int8 int16 int32 int64 rune string '
              'uint uint8 uint16 uint32 uint64 uintptr any true false nil iota append cap close copy delete '
              'len make new panic print println recover min max clear'.split())
TOK = re.compile(r'(?P<c>//[^\n]*|/\*.*?\*/)|(?P<s>`[^`]*`|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])+\')'
                 r'|(?P<n>\b\d[\d_]*(?:\.\d+)?\b)|(?P<i>[A-Za-z_]\w*)|(?P<o>.)', re.S)


def hl(code):
    out, toks = [], list(TOK.finditer(code))
    for idx, m in enumerate(toks):
        t, e = m.group(0), html.escape(m.group(0))
        if m.group('c'): out.append('<span class="c">%s</span>' % e)
        elif m.group('s'): out.append('<span class="s">%s</span>' % e)
        elif m.group('n'): out.append('<span class="n">%s</span>' % e)
        elif m.group('i'):
            nxt = toks[idx + 1].group(0) if idx + 1 < len(toks) else ''
            prev = toks[idx - 1].group(0) if idx > 0 else ''
            if t in KW: out.append('<span class="k">%s</span>' % e)
            elif t in BUILTIN: out.append('<span class="b">%s</span>' % e)
            elif nxt in ('(', '['): out.append('<span class="f">%s</span>' % e)
            elif prev == '.' and t[0].isupper(): out.append('<span class="t">%s</span>' % e)
            else: out.append(e)
        else:
            out.append(e)
    return ''.join(out)


# ----------------------------------------------------------------------------
# API extraction with go doc
# ----------------------------------------------------------------------------
SIG = re.compile(r'^func (?:\((?P<rv>\w+) (?P<rt>\*?[\w\[\]]+)\) )?(?P<name>\w+)(?P<rest>.*)$')


def api(pkg):
    text = go('doc', '-all', pkg).stdout
    items, cur = [], None
    for line in text.split('\n'):
        if line.startswith('func '):
            m = SIG.match(line)
            cur = None
            if m:
                cur = dict(sig=line, doc='', name=m['name'], rt=(m['rt'] or '').lstrip('*'),
                           ptr=(m['rt'] or '').startswith('*'), rv=m['rv'], rest=m['rest'])
                items.append(cur)
        elif cur is not None and line.startswith('    ') and not line.startswith('     '):
            if not cur['doc'] or not cur['doc'].endswith('.'):
                cur['doc'] = (cur['doc'] + ' ' + line.strip()).strip()
        elif cur is not None and not line.strip() and cur['doc']:
            cur = None
        elif line and not line.startswith(' ') and not line.startswith('\t'):
            cur = None
    return items


def short(name, doc):
    d = doc.strip()
    m = re.match(r'(.+?[.:])(\s|$)', d)
    if m:
        d = m.group(1)
    parts = d.split(' ', 1)
    if parts[0] == name and len(parts) > 1:
        d = parts[1]
    d = d.rstrip('.:').strip()
    for pat in (r'^is a (special )?command that (tells the (Bubble Tea )?program to )?', r'^is a helper (function|method) to ',
                r'^is used to ', r'^produces a command that ', r'^is a convenience function for ', r'^is a command used to '):
        d = re.sub(pat, '', d, flags=re.I)
    if not d:
        return ''
    d = d[0].upper() + d[1:]
    if len(d) > 96:
        d = d[:93].rsplit(' ', 1)[0] + '…'
    return d


def R(*names):
    rx = re.compile('^(%s)$' % '|'.join(names))
    return lambda it: bool(rx.match(it['name']))


def nor(it): return it['rt'] == ''
def recv(*types): return lambda it: it['rt'] in types
def AND(*fs): return lambda it: all(f(it) for f in fs)


TEA = [
    ('Program: create, run and control it from outside', lambda i: i['name'] == 'NewProgram' or i['rt'] == 'Program'),
    ('Program options: tea.NewProgram(m, opts...)', lambda i: i['rest'].endswith('ProgramOption')),
    ('Commands: functions that RETURN a tea.Cmd', AND(nor, lambda i: i['rest'].endswith(') Cmd'))),
    ('Commands used as values: return tea.Quit (not tea.Quit())', AND(nor, lambda i: i['rest'].endswith(') Msg'))),
    ('View: what View() returns (content + terminal features)', lambda i: i['name'] in ('NewView', 'NewCursor', 'NewProgressBar') or i['rt'] in ('View', 'ProgressBarState')),
    ('Keyboard messages', recv('Key', 'KeyPressMsg', 'KeyReleaseMsg', 'KeyboardEnhancementsMsg')),
    ('Mouse messages', recv('Mouse', 'MouseClickMsg', 'MouseReleaseMsg', 'MouseWheelMsg', 'MouseMotionMsg')),
    ('Terminal reply messages', lambda i: i['rt'].endswith('Msg')),
    ('Logging (you cannot fmt.Println while a TUI owns the terminal)', R('LogToFile', 'LogToFileWith', 'OpenTTY')),
    ('Other', lambda i: True),
]
LG = [
    ('Style: create, render and compose', lambda i: i['name'] in ('NewStyle', 'Render', 'String', 'SetString', 'Value', 'Copy', 'Inherit', 'Transform') and i['rt'] in ('', 'Style')),
    ('Style: text attributes and colors', AND(recv('Style'), R('Bold', 'Italic', 'Faint', 'Blink', 'Reverse', 'Underline\\w*', 'Strikethrough\\w*', 'Foreground', 'Background', 'Hyperlink', 'ColorWhitespace', 'TabWidth'))),
    ('Style: size and alignment (Width/Height INCLUDE padding and border)', AND(recv('Style'), R('Width', 'Height', 'MaxWidth', 'MaxHeight', 'Align\\w*', 'Inline'))),
    ('Style: padding (inside the border) and margin (outside)', AND(recv('Style'), R('Padding\\w*', 'Margin\\w*'))),
    ('Style: borders', AND(recv('Style'), R('Border\\w*'))),
    ('Style: getters (read back a rule) and frame sizes', AND(recv('Style'), R('Get\\w*'))),
    ('Style: unset rules', AND(recv('Style'), R('Unset\\w*'))),
    ('Layout: join, place and measure rendered strings', AND(nor, R('JoinHorizontal', 'JoinVertical', 'Place', 'PlaceHorizontal', 'PlaceVertical', 'Width', 'Height', 'Size', 'Wrap', 'WithWhitespace\\w*'))),
    ('Border shapes: pass to Style.Border(...)', lambda i: i['rest'].endswith(') Border')),
    ('Colors', lambda i: i['name'] in ('Color', 'Alpha', 'Darken', 'Lighten', 'Complementary', 'Blend1D', 'Blend2D', 'LightDark', 'Complete', 'HasDarkBackground', 'BackgroundColor') or i['rt'] in ('NoColor', 'RGBColor')),
    ('Printing: like fmt, but downsamples colors to the terminal', R('Print', 'Printf', 'Println', 'Fprint', 'Fprintf', 'Fprintln', 'Sprint', 'Sprintf', 'Sprintln')),
    ('Styling parts of a string', R('StyleRanges', 'StyleRunes', 'NewRange')),
    ('Layers and compositing (draw blocks on top of each other)', lambda i: i['rt'] in ('Canvas', 'Compositor', 'Layer', 'LayerHit') or i['name'] in ('NewCanvas', 'NewCompositor', 'NewLayer')),
    ('Other', lambda i: True),
]


def pkg_groups(label):
    return [(label + ': create, options and default keymaps/styles', nor),
            (label + ': Model methods', recv('Model')),
            (label + ': other types', lambda i: True)]


MODULES = [
    dict(id='tea', title='module: bubbletea', sub='charm.land/bubbletea/v2  (import as tea)', color='core',
         pkgs=[('tea', 'charm.land/bubbletea/v2', TEA)]),
    dict(id='lipgloss', title='module: lipgloss', sub='charm.land/lipgloss/v2', color='shapes',
         pkgs=[('lipgloss', 'charm.land/lipgloss/v2', LG)]),
    dict(id='input', title='module: bubbles / input', sub='textinput · textarea · cursor', color='textures',
         pkgs=[(p, 'charm.land/bubbles/v2/' + p, None) for p in ('textinput', 'textarea', 'cursor')]),
    dict(id='collections', title='module: bubbles / collections', sub='list · table · paginator', color='text',
         pkgs=[(p, 'charm.land/bubbles/v2/' + p, None) for p in ('list', 'table', 'paginator')]),
    dict(id='navigation', title='module: bubbles / navigation', sub='viewport · key · help · filepicker', color='models',
         pkgs=[(p, 'charm.land/bubbles/v2/' + p, None) for p in ('viewport', 'key', 'help', 'filepicker')]),
    dict(id='feedback', title='module: bubbles / feedback', sub='spinner · progress · timer · stopwatch', color='audio',
         pkgs=[(p, 'charm.land/bubbles/v2/' + p, None) for p in ('spinner', 'progress', 'timer', 'stopwatch')]),
    dict(id='lgx', title='module: lipgloss / table · list · tree', sub='static (non-interactive) renderers', color='shaders',
         pkgs=[('lipgloss/' + p, 'charm.land/lipgloss/v2/' + p, None) for p in ('table', 'list', 'tree')]),
]
EX_ONLY = {'apps': dict(id='apps', color='apps')}   # example category without a cheatsheet box

IMPORT_IDS = {path: pid for m in MODULES for pid, path, _ in m['pkgs']}
EX_MODULE = [('app_', 'apps'), ('tea_', 'tea'), ('lipgloss_table', 'lgx'), ('lipgloss_tree', 'lgx'), ('lipgloss_', 'lipgloss'),
             ('textinput_', 'input'), ('textarea_', 'input'), ('cursor_', 'input'),
             ('list_', 'collections'), ('table_', 'collections'), ('paginator_', 'collections'),
             ('viewport_', 'navigation'), ('key_', 'navigation'), ('filepicker_', 'navigation'),
             ('spinner_', 'feedback'), ('progress_', 'feedback'), ('timer_', 'feedback')]
ORDER = ['tea', 'lipgloss', 'input', 'collections', 'navigation', 'feedback', 'lgx', 'apps']
MOD_SHORT = {'tea': 'bubbletea', 'lipgloss': 'lipgloss', 'input': 'input', 'collections': 'collections',
             'navigation': 'navigation', 'feedback': 'feedback', 'lgx': 'lipgloss/x', 'apps': 'multi-component apps'}
SKIP_METHODS = {'String', 'Error', 'Write', 'Init'}
OWN = {'Update', 'View', 'Init'}

# ----------------------------------------------------------------------------
# example sources, analysis and screenshots
# ----------------------------------------------------------------------------
SHOT_DRIVER = r'''package main

import (
	"fmt"
	"os"
	"reflect"
	"strconv"
	"strings"
	"time"

	tea "charm.land/bubbletea/v2"
)

var shotCmdType = reflect.TypeOf((*tea.Cmd)(nil)).Elem()

func shotRun(c tea.Cmd, d time.Duration) tea.Msg {
	ch := make(chan tea.Msg, 1)
	go func() { ch <- c() }()
	select {
	case m := <-ch:
		return m
	case <-time.After(d):
		return nil
	}
}

func shotKey(k string) tea.KeyPressMsg {
	named := map[string]rune{"up": tea.KeyUp, "down": tea.KeyDown, "left": tea.KeyLeft, "right": tea.KeyRight,
		"enter": tea.KeyEnter, "tab": tea.KeyTab, "esc": tea.KeyEscape, "space": tea.KeySpace}
	for _, p := range []struct {
		prefix string
		mod    tea.KeyMod
	}{{"shift+", tea.ModShift}, {"ctrl+", tea.ModCtrl}, {"alt+", tea.ModAlt}} {
		if strings.HasPrefix(k, p.prefix) {
			key := shotKey(k[len(p.prefix):])
			key.Mod |= p.mod
			if p.mod != tea.ModShift {
				key.Text = ""
			}
			return key
		}
	}
	if r, ok := named[k]; ok {
		if r == tea.KeySpace {
			return tea.KeyPressMsg{Code: r, Text: " "}
		}
		return tea.KeyPressMsg{Code: r}
	}
	r := []rune(k)[0]
	return tea.KeyPressMsg{Code: r, Text: string(r)}
}

func init() {
	if os.Getenv("SHOT") == "" {
		return
	}
	w, _ := strconv.Atoi(os.Getenv("SHOT_W"))
	h, _ := strconv.Atoi(os.Getenv("SHOT_H"))
	steps, _ := strconv.Atoi(os.Getenv("SHOT_STEPS"))
	wait, _ := time.ParseDuration(os.Getenv("SHOT_WAIT"))
	var m tea.Model = initialModel()
	var queue []tea.Cmd
	pump := func(n int) {
		for i := 0; i < n && len(queue) > 0; i++ {
			c := queue[0]
			queue = queue[1:]
			if c == nil {
				continue
			}
			msg := shotRun(c, wait)
			if msg == nil {
				continue
			}
			if _, ok := msg.(tea.QuitMsg); ok {
				continue
			}
			v := reflect.ValueOf(msg)
			if v.Kind() == reflect.Slice && v.Type().Elem() == shotCmdType {
				for j := 0; j < v.Len(); j++ {
					queue = append(queue, v.Index(j).Interface().(tea.Cmd))
				}
				continue
			}
			var c2 tea.Cmd
			m, c2 = m.Update(msg)
			queue = append(queue, c2)
		}
	}
	queue = append(queue, m.Init())
	var c tea.Cmd
	m, c = m.Update(tea.WindowSizeMsg{Width: w, Height: h})
	queue = append(queue, c)
	pump(steps)
	for _, k := range strings.Fields(os.Getenv("SHOT_KEYS")) {
		if strings.HasPrefix(k, "t:") {
			for _, r := range strings.ReplaceAll(k[2:], "_", " ") {
				m, c = m.Update(tea.KeyPressMsg{Code: r, Text: string(r)})
				queue = append(queue, c)
			}
		} else {
			m, c = m.Update(shotKey(k))
			queue = append(queue, c)
		}
		pump(steps)
	}
	fmt.Print(m.View().Content)
	os.Exit(0)
}
'''

# name: (keys, steps, wait). Keys: "t:text_with_underscores_as_spaces", "down", "ctrl+a"...
SHOTS = {
    'tea_basic_counter': ('up up up', 3, '50ms'), 'tea_tick': ('', 4, '1100ms'), 'tea_async_cmd': ('', 3, '1s'),
    'tea_batch_sequence': ('b', 8, '1s'), 'lipgloss_place': ('right', 2, '50ms'),
    'textinput_basic': ('t:Bulbasaur', 1, '50ms'), 'textinput_form': ('t:Ada tab t:ada@example.com tab t:secret', 1, '50ms'),
    'textarea_basic': ('t:It_was_a_dark_and_stormy_night. enter t:The_terminal_blinked.', 1, '50ms'),
    'list_default': ('down down', 2, '50ms'), 'list_custom_delegate': ('down space down', 2, '50ms'),
    'table_interactive': ('down down enter', 2, '50ms'), 'viewport_pager': ('down down down', 2, '50ms'),
    'key_help': ('right right down ?', 1, '50ms'), 'spinner_basic': ('', 6, '150ms'), 'progress_bar': ('', 60, '600ms'),
    'timer_stopwatch': ('', 25, '150ms'), 'paginator_pages': ('right', 1, '50ms'),
    'app_mail_reader': ('down', 4, '600ms'), 'app_chat': ('t:Hello_there,_bot! enter', 4, '1s'),
    'app_signup_wizard': ('t:Ada_Lovelace enter t:ada_l', 1, '50ms'), 'app_file_browser': ('down down', 3, '300ms'),
    'app_dashboard': ('down', 14, '1200ms'), 'app_search_table': ('t:o', 1, '50ms'),
    'tea_clipboard_paste': ('c', 1, '50ms'), 'tea_real_cursor': ('t:hello', 1, '50ms'),
    'tea_keyboard_events': ('a A enter ctrl+x', 1, '50ms'), 'tea_native_progress': ('', 20, '250ms'),
    'textinput_suggestions': ('t:git_ch', 1, '50ms'), 'textarea_editor': ('ctrl+a', 1, '50ms'),
    'list_advanced': ('a down', 2, '50ms'), 'table_keys_help': ('s down', 1, '50ms'), 'viewport_search': ('n', 1, '50ms'),
    'key_dynamic_bindings': ('p ?', 1, '50ms'), 'spinner_gallery': ('', 30, '100ms'), 'progress_static': ('right', 1, '50ms'),
    'timer_controls': ('space', 12, '150ms'),
    'textarea_cursor_api': ('f1 f1 f5', 1, '50ms'), 'textinput_api_tour': ('t:b', 1, '50ms'),
    'viewport_scroll_api': ('d l', 1, '50ms'), 'list_api_tour': ('f', 1, '50ms'),
    'table_paginator_api': ('n w', 1, '50ms'), 'progress_timer_extras': ('+ +', 25, '60ms'),
}
SANDBOX_FILES = {'README.md': '# demo\n\nA folder to browse.\n', 'main.go': 'package main\n\nfunc main() {}\n',
                 'notes.txt': 'buy milk\ncall mom\n', 'logo.png': '', 'go.mod': 'module demo\n', 'assets/style.css': ''}


def sources_from_html():
    srcs = {}
    for f in sorted(glob.glob(os.path.join(DOCS, 'examples', '*.html'))):
        m = re.search(r'<script type="text/plain" id="rawsrc">(.*?)</script>', open(f).read(), re.S)
        if m:
            srcs[os.path.basename(f)[:-5]] = m.group(1).replace('<\\/script', '</script')
    return srcs


def sources_from_dir(d):
    return {name: open(os.path.join(d, name, 'main.go')).read()
            for name in sorted(os.listdir(d)) if os.path.isfile(os.path.join(d, name, 'main.go'))}


def make_module(srcs, tmp):
    mod = open(os.path.join(ROOT, 'go.mod')).read()
    mod = re.sub(r'^module .*$', 'module examples', mod, flags=re.M)
    mod = re.sub(r'\n\s*github.com/mattn/go-sqlite3[^\n]*', '', mod)
    open(os.path.join(tmp, 'go.mod'), 'w').write(mod)
    shutil.copy(os.path.join(ROOT, 'go.sum'), tmp)
    for name, src in srcs.items():
        os.makedirs(os.path.join(tmp, name), exist_ok=True)
        open(os.path.join(tmp, name, 'main.go'), 'w').write(src)


def vet(tmp, env):
    r = go('vet', './...', cwd=tmp, env=env, timeout=1200)
    if r.returncode != 0:
        sys.exit('go vet failed:\n' + r.stderr)
    r = subprocess.run(['gofmt', '-l', '.'], cwd=tmp, capture_output=True, text=True)
    if r.stdout.strip():
        sys.exit('gofmt would change:\n' + r.stdout)


def screenshot(tmp, name, src, env):
    d = os.path.join(tmp, name)
    is_tea = 'initialModel' in src
    if is_tea:
        open(os.path.join(d, 'zz_shot.go'), 'w').write(SHOT_DRIVER)
    binp = os.path.join(tmp, 'bin', name)
    r = go('build', '-o', binp, '.', cwd=d, env=env, timeout=600)
    if is_tea:
        os.remove(os.path.join(d, 'zz_shot.go'))
    if r.returncode != 0:
        print('  build failed:', name, r.stderr[-300:])
        return ''
    sandbox = os.path.join(tmp, 'sandbox')
    keys, steps, wait = SHOTS.get(name, ('', 2, '50ms'))
    e = dict(env, CLICOLOR_FORCE='1', COLORTERM='truecolor', TERM='xterm-256color')
    if is_tea:
        e.update(SHOT='1', SHOT_W='80', SHOT_H='24', SHOT_STEPS=str(steps), SHOT_WAIT=wait, SHOT_KEYS=keys)
    try:
        r = subprocess.run([binp], cwd=sandbox, env=e, capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        print('  timeout:', name)
        return ''
    return r.stdout


def analyze(src, api_names):
    block = src.split('import (', 1)[1].split(')', 1)[0] if 'import (' in src else ''
    imports, other = {}, set()
    for m in re.finditer(r'^\s*(?:(\w+)\s+)?"([^"]+)"', block, re.M):
        alias, path = m.group(1), m.group(2)
        a = alias or path.rsplit('/', 1)[-1]
        if path in IMPORT_IDS:
            imports[a] = IMPORT_IDS[path]
        else:
            other.add(a)
    used = []

    def add(k):
        if k not in used:
            used.append(k)
    code = re.sub(r'//[^\n]*', '', src)
    code = re.sub(r'"(?:\\.|[^"\\\n])*"', '""', code)
    for m in re.finditer(r'\b(\w+)\.([A-Z]\w*)', code):
        if m.group(1) in imports:
            add('%s.%s' % (imports[m.group(1)], m.group(2)))
    for m in re.finditer(r'(\w+)?\.\s*([A-Z]\w*)\(', code):
        before, name = m.group(1), m.group(2)
        if before in imports or before in other or name in SKIP_METHODS:
            continue
        if name in OWN and before in ('m', None):
            continue
        if name == 'Render' and 'lipgloss' in imports.values():
            add('lipgloss.Render')
            continue
        cands = [pid for pid in imports.values() if name in api_names.get(pid, ())]
        if any(c not in ('tea', 'lipgloss') for c in cands):
            cands = [c for c in cands if c not in ('tea', 'lipgloss')]
        for pid in cands:
            add('%s.%s' % (pid, name))
    # struct fields set directly (m.input.Placeholder = ...) count as uses of the package too
    return used


def parse_header(src):
    lines = []
    for l in src.splitlines():
        if not l.startswith('//'):
            break
        lines.append(l[2:].strip())
    lib, _, name = lines[0].partition(' example - ')
    stars = re.search(r'\[([★☆]+)\]', '\n'.join(lines)).group(1)
    desc, keys = [], ''
    for l in lines[3:]:
        if l.startswith('Example complexity'):
            continue
        if l.startswith(('Keys:', 'Mouse:')):
            keys = l
            continue
        desc.append(l)
    return dict(lib=lib, short=name, stars=stars.count('★'), desc=' '.join(desc).strip(), keys=keys)


# ----------------------------------------------------------------------------
# hand-written cheatsheet boxes
# ----------------------------------------------------------------------------
STRUCTS = r'''// ---- bubbletea ----
type Model interface {
    Init() Cmd                         // First command to run (or nil)
    Update(Msg) (Model, Cmd)           // React to a message, return new state + next command
    View() View                        // Render the state (called after every Update)
}
type Msg = uv.Event                    // Any value can be a message
type Cmd func() Msg                    // Runs in a goroutine; its result is sent to Update
type BatchMsg []Cmd                    // What tea.Batch produces (handled by the runtime)

type View struct {
    Content         string             // The rendered screen (styled string)
    AltScreen       bool               // Full-screen alternate buffer
    MouseMode       MouseMode          // MouseModeNone | MouseModeCellMotion | MouseModeAllMotion
    Cursor          *Cursor            // Real terminal cursor (nil = hidden)
    WindowTitle     string             // Terminal window title
    ReportFocus     bool               // Receive FocusMsg / BlurMsg
    BackgroundColor color.Color        // Set the terminal background
    ForegroundColor color.Color        // Set the terminal foreground
    ProgressBar     *ProgressBar       // Native terminal progress bar (OSC 9;4)
    OnMouse         func(MouseMsg) Cmd // Mouse handler tied to this frame's content
    DisableBracketedPasteMode bool
    KeyboardEnhancements      KeyboardEnhancements // ReportEventTypes -> KeyReleaseMsg
}
type Cursor struct { Position; Color color.Color; Shape CursorShape; Blink bool }
// CursorBlock | CursorUnderline | CursorBar
type ProgressBar struct { State ProgressBarState; Value int }
// ProgressBarNone | ProgressBarDefault | ProgressBarError | ProgressBarIndeterminate | ProgressBarWarning

type WindowSizeMsg struct { Width, Height int } // Sent at start-up and on every resize
type KeyPressMsg Key                   // A key was pressed: switch on msg.String()
type KeyReleaseMsg Key                 // Needs View.KeyboardEnhancements.ReportEventTypes
type Key struct {
    Text        string                 // Printable text ("a", "A", "é"); empty for special keys
    Mod         KeyMod                 // ModCtrl | ModAlt | ModShift | ModSuper ... (Mod.Contains)
    Code        rune                   // KeyEnter, KeyTab, KeyUp, 'a' ...
    ShiftedCode rune                   // 'A' for shift+a (kitty protocol)
    BaseCode    rune                   // Key on a US layout (kitty protocol)
    IsRepeat    bool                   // Key is being held down
}
// msg.String() examples: "a"  "A"  "enter"  "space"  "tab"  "shift+tab"  "esc"
//                        "up"  "down"  "left"  "right"  "ctrl+c"  "alt+x"  "f1"
type Mouse struct { X, Y int; Button MouseButton; Mod KeyMod }
type MouseClickMsg Mouse               // also MouseReleaseMsg, MouseWheelMsg, MouseMotionMsg
// Buttons: MouseLeft MouseMiddle MouseRight MouseWheelUp MouseWheelDown MouseWheelLeft MouseWheelRight
type PasteMsg struct { Content string } // Bracketed paste (PasteStartMsg / PasteEndMsg around it)
type ClipboardMsg struct { Content string; Selection byte } // Reply to tea.ReadClipboard
type FocusMsg struct{}                 // Terminal gained focus (View.ReportFocus)
type BlurMsg struct{}                  // Terminal lost focus
type BackgroundColorMsg struct{ ... }  // Reply to tea.RequestBackgroundColor: msg.IsDark()
type CursorPositionMsg struct { X, Y int } // Reply to tea.RequestCursorPosition
type TerminalVersionMsg struct { Name string } // Reply to tea.RequestTerminalVersion
type ColorProfileMsg struct { colorprofile.Profile } // Sent at start-up
type EnvMsg uv.Environ                 // Sent at start-up: msg.Getenv("TERM")
type ResumeMsg struct{}                // Back from tea.Suspend (ctrl+z, then fg)
type QuitMsg struct{}                  // Sent by tea.Quit (WithFilter can drop it)

// ---- bubbles: public fields you set directly ----
type textinput.Model struct {
    Prompt          string             // Text before the input (default "> ")
    Placeholder     string             // Shown while empty
    EchoMode        EchoMode           // EchoNormal | EchoPassword | EchoNone
    EchoCharacter   rune               // Mask character for EchoPassword
    CharLimit       int                // 0 = no limit
    Validate        ValidateFunc       // func(string) error, result in .Err
    ShowSuggestions bool               // Enable SetSuggestions completion
    KeyMap          KeyMap             // AcceptSuggestion, NextSuggestion, WordForward ...
    Err             error
}
type textarea.Model struct {
    Prompt, Placeholder  string
    ShowLineNumbers      bool
    CharLimit            int
    MaxHeight, MaxWidth  int
    DynamicHeight        bool          // Grow with content between MinHeight and MaxHeight
    MinHeight            int
    EndOfBufferCharacter rune
    KeyMap               KeyMap        // InsertNewline, WordForward, ...
}
type list.Model struct {
    Title             string
    Styles            Styles           // Title, TitleBar, StatusBar, PaginationStyle, HelpStyle ...
    InfiniteScrolling bool
    KeyMap            KeyMap
    Filter            FilterFunc       // DefaultFilter (fuzzy) | UnsortedFilter
    Paginator         paginator.Model
    Help              help.Model
    FilterInput       textinput.Model
    AdditionalShortHelpKeys, AdditionalFullHelpKeys func() []key.Binding
}
type list.Item interface { FilterValue() string }
type list.DefaultItem interface { Item; Title() string; Description() string }
type list.ItemDelegate interface {
    Render(w io.Writer, m Model, index int, item Item)  // Draw one item
    Height() int                                       // Lines per item
    Spacing() int                                      // Blank lines between items
    Update(msg tea.Msg, m *Model) tea.Cmd              // Item-level keys
}
type list.DefaultDelegate struct { ShowDescription bool; Styles DefaultItemStyles; UpdateFunc ...; ShortHelpFunc ... }
// list.FilterState: Unfiltered | Filtering | FilterApplied
type table.Column struct { Title string; Width int }
// bubbles/table needs WithWidth/SetWidth: with width 0 it draws no rows
type table.Row []string
type table.Styles struct { Header, Cell, Selected lipgloss.Style }
type viewport.Model struct {
    SoftWrap, FillHeight, MouseWheelEnabled bool
    MouseWheelDelta int
    Style           lipgloss.Style
    KeyMap          KeyMap
    LeftGutterFunc  GutterFunc         // func(GutterContext{Index, TotalLines, Soft}) string
    HighlightStyle, SelectedHighlightStyle lipgloss.Style
    StyleLineFunc   func(int) lipgloss.Style
}
type filepicker.Model struct {
    CurrentDirectory string; AllowedTypes []string
    ShowHidden, ShowPermissions, ShowSize, DirAllowed, FileAllowed, AutoHeight bool
    Path string                        // Set after a selection (see DidSelectFile)
}
type key.Binding struct{ ... }         // key.NewBinding(key.WithKeys(...), key.WithHelp(k, desc))
type help.KeyMap interface {
    ShortHelp() []key.Binding          // One line
    FullHelp() [][]key.Binding         // Columns (help.ShowAll = true)
}
type help.Model struct { ShowAll bool; ShortSeparator, FullSeparator, Ellipsis string; Styles Styles }
type spinner.Model struct { Spinner Spinner; Style lipgloss.Style }
type spinner.Spinner struct { Frames []string; FPS time.Duration }
// spinner.Line Dot MiniDot Jump Pulse Points Globe Moon Monkey Meter Hamburger Ellipsis
type paginator.Model struct { Type Type; Page, PerPage, TotalPages int; ActiveDot, InactiveDot, ArabicFormat string }
// paginator.Arabic ("2/5") | paginator.Dots ("○ • ○")
// cursor.Mode: CursorBlink | CursorStatic | CursorHide'''

COLORS = r'''// ---- lipgloss.Color(s string) color.Color ----
lipgloss.Color("#FF5F87")              // True color (hex)
lipgloss.Color("205")                  // ANSI 256 palette
lipgloss.Color("5")                    // ANSI 16 palette
lipgloss.NoColor{}                     // Terminal default
// Any image/color.Color works too: color.RGBA{R: 255, A: 255}

// ---- 4-bit constants (ansi.BasicColor) ----
lipgloss.Black    lipgloss.BrightBlack
lipgloss.Red      lipgloss.BrightRed
lipgloss.Green    lipgloss.BrightGreen
lipgloss.Yellow   lipgloss.BrightYellow
lipgloss.Blue     lipgloss.BrightBlue
lipgloss.Magenta  lipgloss.BrightMagenta
lipgloss.Cyan     lipgloss.BrightCyan
lipgloss.White    lipgloss.BrightWhite

// ---- adaptive colors ----
isDark := lipgloss.HasDarkBackground(os.Stdin, os.Stdout)
c := lipgloss.LightDark(isDark)        // func(light, dark color.Color) color.Color
fg := c(lipgloss.Color("#333"), lipgloss.Color("#EEE"))
pick := lipgloss.Complete(profile)     // func(ansi, ansi256, truecolor color.Color) color.Color
// Inside Bubble Tea: Init returns tea.RequestBackgroundColor,
// then handle tea.BackgroundColorMsg -> msg.IsDark()

// ---- Position (0 = top/left, 0.5 = center, 1 = bottom/right) ----
lipgloss.Top     lipgloss.Left         // 0.0
lipgloss.Center                        // 0.5
lipgloss.Bottom  lipgloss.Right        // 1.0

// ---- Size: Width/Height are the OUTER size in v2 ----
s := lipgloss.NewStyle().Border(lipgloss.RoundedBorder()).Padding(0, 1).Width(20)
lipgloss.Width(s.Render("hi"))         // 20 (border + padding included)
inner := 20 - s.GetHorizontalFrameSize() // 16 cells left for content

// ---- Borders ----
lipgloss.NormalBorder()      ┌─┐       lipgloss.RoundedBorder()  ╭─╮
lipgloss.ThickBorder()       ┏━┓       lipgloss.DoubleBorder()   ╔═╗
lipgloss.BlockBorder()       ███       lipgloss.HiddenBorder()   (spaces)
lipgloss.OuterHalfBlockBorder() ▛▀▜    lipgloss.InnerHalfBlockBorder() ▗▄▖
lipgloss.ASCIIBorder()       +-+       lipgloss.MarkdownBorder() |-|
// Style.Border(b, top, right, bottom, left) - sides follow CSS order
// BorderForeground(top, right, bottom, left) or BorderForegroundBlend(c1, c2, ...)

// ---- CSS-like shorthand (Padding / Margin) ----
.Padding(1)          // all sides
.Padding(1, 2)       // vertical, horizontal
.Padding(1, 2, 3)    // top, horizontal, bottom
.Padding(1, 2, 3, 4) // top, right, bottom, left

// ---- Underline styles: Style.UnderlineStyle(u) ----
lipgloss.UnderlineSingle  lipgloss.UnderlineDouble  lipgloss.UnderlineCurly
lipgloss.UnderlineDotted  lipgloss.UnderlineDashed  lipgloss.UnderlineNone

// ---- table / list / tree enumerators ----
table.HeaderRow                        // row index passed to StyleFunc for headers (-1)
list.Bullet  list.Dash  list.Asterisk  list.Arabic  list.Alphabet  list.Roman
tree.DefaultEnumerator   tree.RoundedEnumerator   tree.DefaultIndenter
// custom: func(items list.Items, index int) string'''


# ----------------------------------------------------------------------------
# page chrome (matches docs/common/main.css)
# ----------------------------------------------------------------------------
def header(active, root=''):
    links = [('index.html', 'about'), ('examples.html', 'examples'), ('cheatsheet.html', 'cheatsheet')]
    menu = ''.join('<a %shref="%s%s">%s</a>' % ('id="active" ' if t == active else '', root, h, t) for h, t in links)
    ext = ('<a href="https://pkg.go.dev/charm.land/bubbletea/v2" target="_blank">pkg.go.dev</a>'
           '<a href="https://github.com/charmbracelet" target="_blank">github</a>')
    return '''<div class="header-container"><div class="header">
  <a id="logo" href="%sindex.html" title="tui docs"><span>tui docs</span></a>
  <div class="nav-container">
    <button class="btn-dark" onclick="toggleDarkMode()" title="switch light / dark theme">◐ theme</button>
    <div class="menu">%s%s</div>
  </div>
</div></div>''' % (root, menu, ext)


def page(title, body, active, V, root='', scripts=''):
    foot = ('<div class="footer"><p>Bubble Tea %s · Bubbles %s · Lip Gloss %s — unofficial quick reference built for GoNotes. '
            'APIs extracted with <code>go doc</code>; every example compiles. Libraries © Charmbracelet, MIT license.</p></div>'
            % (V['bubbletea'], V['bubbles'], V['lipgloss']))
    return '''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%s</title>
<link rel="stylesheet" href="%scommon/main.css">

<script>
(function () {
  const saved = localStorage.getItem('theme');
  const dark = saved ? saved === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
  if (dark) document.documentElement.classList.add('darkmode');
})();
function toggleDarkMode() {
  const on = document.documentElement.classList.toggle('darkmode');
  localStorage.setItem('theme', on ? 'dark' : 'light');
}
</script>
</head>
<body>
%s
<div class="page%s">
%s
%s
</div>
%s
</body>
</html>
''' % (html.escape(title), root, header(active, root), ' wide' if active == 'cheatsheet' else '', body, foot, scripts)


def stars(n):
    return '⭐' * n + '☆' * (4 - n)


def anchor(key):
    return 'fn-' + re.sub(r'[^A-Za-z0-9]+', '-', key)


def sig_prefix(pkgid, it):
    alias = 'tea' if pkgid == 'tea' else pkgid.rsplit('/', 1)[-1]
    if it['rt']:
        rt = it['rt'] if pkgid in ('tea', 'lipgloss') else alias + '.' + it['rt']
        return 'func (%s %s%s) ' % (it['rv'], '*' if it['ptr'] else '', rt)
    return 'func %s.' % alias


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', help='directory with <name>/main.go (default: read from docs/examples/*.html)')
    ap.add_argument('--no-shots', action='store_true', help='reuse the thumbnails already in the pages')
    args = ap.parse_args()

    V = versions()
    print('versions:', V)
    APIS = {pid: api(path) for m in MODULES for pid, path, _ in m['pkgs']}
    API_NAMES = {pid: {it['name'] for it in items} for pid, items in APIS.items()}

    srcs = sources_from_dir(args.src) if args.src else sources_from_html()
    old_shots = {}
    for name in srcs:
        f = os.path.join(DOCS, 'examples', name + '.html')
        if os.path.exists(f):
            m = re.search(r'<pre class="term full">(.*?)</pre>', open(f).read(), re.S)
            if m:
                old_shots[name] = m.group(1)

    examples = []
    with tempfile.TemporaryDirectory(prefix='tuidocs-') as tmp:
        make_module(srcs, tmp)
        env = dict(os.environ, GOFLAGS='-mod=mod')
        print('go vet + gofmt on %d examples...' % len(srcs))
        vet(tmp, env)
        if not args.no_shots:
            sb = os.path.join(tmp, 'sandbox')
            for rel, content in SANDBOX_FILES.items():
                os.makedirs(os.path.dirname(os.path.join(sb, rel)), exist_ok=True)
                open(os.path.join(sb, rel), 'w').write(content)
        for name, src in srcs.items():
            meta = parse_header(src)
            mod = next(m for pre, m in EX_MODULE if name.startswith(pre))
            if args.no_shots:
                shot = old_shots.get(name, '')
            else:
                print('  shot', name)
                shot = ansi_to_html(screenshot(tmp, name, src, env))
            examples.append(dict(name=name, src=src, mod=mod, uses=analyze(src, API_NAMES), shot=shot, **meta))

    examples.sort(key=lambda e: (ORDER.index(e['mod']), e['stars'], e['name']))
    USED_BY = {}
    for e in examples:
        for k in e['uses']:
            USED_BY.setdefault(k, []).append(e['name'])
    color_of = {m['id']: m['color'] for m in MODULES}
    color_of.update({k: v['color'] for k, v in EX_ONLY.items()})

    os.makedirs(os.path.join(DOCS, 'examples'), exist_ok=True)

    # --- cheatsheet -------------------------------------------------------
    seen = set()

    def render_line(pkgid, it, width):
        prefix = sig_prefix(pkgid, it)
        plain = prefix + it['name'] + it['rest']
        key = '%s.%s' % (pkgid, it['name'])
        aid, attrs = anchor(key), ''
        if aid not in seen:
            seen.add(aid)
            attrs = ' id="%s"' % aid
        name_html = html.escape(it['name'])
        if key in USED_BY:
            n = len(USED_BY[key])
            name_html = '<a class="fn used"%s href="examples.html?fn=%s" title="used in %d example%s">%s</a>' % (
                attrs, html.escape(key), n, 's' if n > 1 else '', name_html)
        else:
            name_html = '<span class="fn"%s>%s</span>' % (attrs, name_html)
        comment = short(it['name'], it['doc'])
        line = hl(prefix) + name_html + hl(it['rest'])
        if comment:
            line += ' ' * max(1, width - len(plain) + 1) + '<span class="c">// %s</span>' % html.escape(comment)
        return '    ' + line

    def render_module(mod):
        out = []
        for pkgid, _, groups in mod['pkgs']:
            items, used = APIS[pkgid], set()
            for header_text, pred in (groups or pkg_groups(pkgid)):
                sel = [it for it in items if id(it) not in used and pred(it)]
                for it in sel:
                    used.add(id(it))
                if not sel:
                    continue
                width = min(max(len(sig_prefix(pkgid, it) + it['name'] + it['rest']) for it in sel), 80)
                out.append('    <span class="c">// %s</span>' % html.escape(header_text))
                out.extend(render_line(pkgid, it, width) for it in sel)
                out.append('')
        return '\n'.join(out).rstrip()

    total = sum(len(v) for v in APIS.values())
    covered = sum(1 for pid, items in APIS.items() for n in {it['name'] for it in items} if '%s.%s' % (pid, n) in USED_BY)
    distinct = sum(len(v) for v in API_NAMES.values())
    cs = ['<div id="csheader">',
          '<p id="title">Bubble Tea · Bubbles · Lip Gloss — the Elm architecture for your terminal</p>',
          '<p id="plinks">[<a href="https://github.com/charmbracelet/bubbletea">bubbletea</a>]'
          '[<a href="https://github.com/charmbracelet/bubbles">bubbles</a>]'
          '[<a href="https://github.com/charmbracelet/lipgloss">lipgloss</a>]'
          '[<a href="https://pkg.go.dev/charm.land/bubbletea/v2">pkg.go.dev</a>]</p>',
          '<p id="version">bubbletea %s · bubbles %s · lipgloss %s quick reference card  '
          '[<a id="downpdf" href="javascript:window.print()">print / save as PDF</a>]</p>' % (V['bubbletea'], V['bubbles'], V['lipgloss']),
          '</div>',
          '<p class="hint">Function names <a class="fn used" href="examples.html">underlined like this</a> are used in at least one '
          'example: click to see which. %d of %d distinct names (%d signatures) are covered by the %d examples.</p>' % (covered, distinct, total, len(examples)),
          '<p class="jump">' + ' '.join('<a class="chip %s" href="#p%s">%s</a>' % (m['color'], m['id'], m['title'].replace('module: ', '')) for m in MODULES)
          + ' <a class="chip structs" href="#pstructs">structs</a> <a class="chip colors" href="#pcolors">colors</a></p>']
    for m in MODULES:
        cs.append('<p class="ptitle %s" id="p%s">%s <span class="sub">%s</span> <a href="#p%s">→</a></p>' % (
            m['color'], m['id'], m['title'], html.escape(m['sub']), m['id']))
        cs.append('<div class="module %s"><pre><code>%s</code></pre></div>' % (m['color'], render_module(m)))
    cs.append('<div id="fullgroup"><div class="leftgroup"><p class="ptitle structs" id="pstructs">structs</p>'
              '<div class="module structs"><pre><code>%s</code></pre></div></div>' % hl(STRUCTS))
    cs.append('<div class="rightgroup"><p class="ptitle colors" id="pcolors">colors · positions · borders</p>'
              '<div class="module colors"><pre><code>%s</code></pre></div></div></div>' % hl(COLORS))
    open(os.path.join(DOCS, 'cheatsheet.html'), 'w').write(page('tui docs - cheatsheet', '\n'.join(cs), 'cheatsheet', V))

    # --- examples gallery ---------------------------------------------------
    present = [k for k in ORDER if any(e['mod'] == k for e in examples)]
    filters = ''.join('<div class="filter legendButton %s" data-filter="%s">%s</div>' % (color_of[k], k, MOD_SHORT[k]) for k in present)
    cards = []
    for e in examples:
        cards.append('<div class="mix f%s" data-mod="%s" data-name="%s" data-fns="%s">'
                     '<a href="examples/%s.html" title="%s"><pre class="term thumb">%s</pre>'
                     '<div class="extext"><p>%s</p></div></a>'
                     '<div class="cardlabel"><span class="difficulty">%s</span> <span class="exname">%s</span></div></div>' % (
                         color_of[e['mod']], e['mod'], e['name'], html.escape(' '.join(e['uses'])), e['name'], html.escape(e['desc']),
                         e['shot'], html.escape(e['short']), stars(e['stars']), e['name']))
    body = '''<div class="content">
<p>Examples are organized by colors depending on the library module they focus on. Every example is a complete
<code>main.go</code> that compiles against the versions above; the thumbnails are the real output of each program's
<code>View()</code>. The <b>multi-component apps</b> show several Bubbles working together.</p>
<p>Click on a module to filter examples:</p>
<div id="filter_menu"><div class="filter legendButton all active" data-filter="all">all</div>%s</div>
<p id="filter_function_label">Or filter by the functions used in the example:</p>
<div id="filter_function"><input type="text" placeholder="function name, e.g. tea.Batch or SetSize"><p id="matches_counter"></p></div>
<p>Examples are rated by complexity with stars: one star (⭐☆☆☆) for the basic ones and four stars (⭐⭐⭐⭐) for the most complex.</p>
<div id="container">%s</div>
</div>''' % (filters, '\n'.join(cards))
    open(os.path.join(DOCS, 'examples.html'), 'w').write(page('tui docs - examples', body, 'examples', V,
                                                              scripts='<script src="common/examples.js"></script>'))

    # --- example pages ----------------------------------------------------
    keep = set()
    for i, e in enumerate(examples):
        prev_e = examples[i - 1] if i > 0 else None
        next_e = examples[i + 1] if i + 1 < len(examples) else None
        color = color_of[e['mod']]
        chips = []
        for k in e['uses']:
            pid, _, nm = k.rpartition('.')
            if nm in API_NAMES.get(pid, ()):
                chips.append('<a class="chip %s" href="../cheatsheet.html#%s">%s</a>' % (color, anchor(k), html.escape(k)))
            else:
                chips.append('<span class="chip type">%s</span>' % html.escape(k))
        run = 'mkdir %s && cd %s\ngo mod init %s\n# save the code below as main.go, then:\ngo mod tidy\ngo run .' % (
            e['name'], e['name'], e['name'])
        n_lines = len(e['src'].rstrip('\n').split('\n'))
        nav = '<div class="exnav">%s<a href="../examples.html">all examples</a>%s</div>' % (
            '<a href="%s.html">← %s</a>' % (prev_e['name'], prev_e['name']) if prev_e else '<span></span>',
            '<a href="%s.html">%s →</a>' % (next_e['name'], next_e['name']) if next_e else '<span></span>')
        body = '''<div class="content example %s">
%s
<h1><span class="lib">%s</span> · %s <span class="difficulty">%s</span></h1>
<p class="exdesc">%s</p>
%s
<div class="screen"><div class="screenbar"><i></i><i></i><i></i><span>go run .  —  80×24</span></div><pre class="term full">%s</pre></div>
<p class="usedlabel">Functions and types used (click to open in the cheatsheet):</p>
<p class="chips">%s</p>
<div class="exbuttons">
  <button class="exdownbtn" id="copybtn">copy code</button>
  <a class="exdownbtn" id="dlbtn" download="main.go">download main.go</a>
</div>
<p class="usedlabel">Run it:</p>
<pre class="runbox">%s</pre>
<div class="codebox"><pre class="lines">%s</pre><pre class="code"><code>%s</code></pre></div>
%s
<script type="text/plain" id="rawsrc">%s</script>
</div>''' % (color, nav, html.escape(e['lib']), html.escape(e['short']), stars(e['stars']), html.escape(e['desc']),
             '<p class="keys">%s</p>' % html.escape(e['keys']) if e['keys'] else '', e['shot'],
             ' '.join(chips), html.escape(run), '\n'.join(str(n) for n in range(1, n_lines + 1)),
             hl(e['src'].rstrip('\n')), nav, e['src'].replace('</script', '<\\/script'))
        script = '''<script>
const src = document.getElementById('rawsrc').textContent;
document.getElementById('dlbtn').href = URL.createObjectURL(new Blob([src], {type: 'text/plain'}));
document.getElementById('copybtn').onclick = function () {
  navigator.clipboard.writeText(src).then(() => { this.textContent = 'copied ✔'; setTimeout(() => this.textContent = 'copy code', 1500); });
};
</script>'''
        open(os.path.join(DOCS, 'examples', e['name'] + '.html'), 'w').write(
            page('tui docs - %s' % e['name'].replace('_', ' '), body, 'examples', V, root='../', scripts=script))
        keep.add(e['name'] + '.html')
    for f in os.listdir(os.path.join(DOCS, 'examples')):
        if f.endswith('.html') and f not in keep:
            os.remove(os.path.join(DOCS, 'examples', f))

    # --- index --------------------------------------------------------------
    write_index(examples, V)

    unused = sorted('%s.%s' % (pid, n) for pid, names in API_NAMES.items() for n in names if '%s.%s' % (pid, n) not in USED_BY)
    print('examples: %d   covered names: %d/%d' % (len(examples), covered, distinct))
    print('not used by any example (%d):' % len(unused))
    print('  ' + ', '.join(unused))


LOOP_SVG = '''<svg viewBox="0 0 660 285" xmlns="http://www.w3.org/2000/svg" font-family="Courier New, monospace" font-size="15">
<defs><marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#505050"/></marker></defs>
<g stroke-width="5">
<rect x="20" y="20" width="150" height="60" fill="#ebddae" stroke="#d3b157"/>
<rect x="20" y="112" width="150" height="60" fill="#e1e1e1" stroke="#898888"/>
<rect x="20" y="205" width="150" height="60" fill="#ffffff" stroke="#505050"/>
<rect x="255" y="20" width="150" height="60" fill="#f0d6d6" stroke="#e66666"/>
<rect x="490" y="112" width="150" height="60" fill="#c8eabf" stroke="#75a06d"/>
<rect x="255" y="205" width="150" height="60" fill="#bedce8" stroke="#5d9cbd"/>
</g>
<g fill="#303030" text-anchor="middle">
<text x="95" y="47" font-weight="bold">Cmd</text><text x="95" y="66" font-size="12">func() Msg</text>
<text x="95" y="139" font-weight="bold">Msg</text><text x="95" y="158" font-size="12">any value</text>
<text x="95" y="232" font-weight="bold">terminal</text><text x="95" y="251" font-size="12">screen + input</text>
<text x="330" y="47" font-weight="bold">Update</text><text x="330" y="66" font-size="12">(Model, Cmd)</text>
<text x="565" y="139" font-weight="bold">Model</text><text x="565" y="158" font-size="12">your state</text>
<text x="330" y="232" font-weight="bold">View</text><text x="330" y="251" font-size="12">() tea.View</text>
</g>
<g stroke="#505050" stroke-width="2.5" fill="none" marker-end="url(#ar)">
<path d="M172,135 C215,135 215,60 251,55"/>
<path d="M407,55 C470,58 520,80 545,108"/>
<path d="M545,176 C520,215 470,235 409,235"/>
<path d="M253,235 L174,235"/>
<path d="M253,35 L174,35"/>
<path d="M95,82 L95,108" stroke-dasharray="5 4"/>
<path d="M95,203 L95,176"/>
</g>
<g fill="#828282" font-size="12">
<text x="180" y="28">returns</text>
<text x="104" y="100">result (goroutine)</text>
<text x="102" y="192">keys, mouse, resize</text>
<text x="182" y="228">draws</text>
<text x="408" y="104">new state</text>
<text x="556" y="200">read by</text>
</g>
</svg>'''


def write_index(examples, V):
    lib_cards = [
        ('core', 'Bubble Tea', 'charm.land/bubbletea/v2',
         'The framework. Your program is a Model with three methods: Init, Update and View. Everything that happens is a Msg; anything slow is a Cmd.'),
        ('textures', 'Bubbles', 'charm.land/bubbles/v2/…',
         'Ready-made components (text inputs, lists, tables, viewports, spinners…). Each one is a tiny Bubble Tea model you embed in yours.'),
        ('shapes', 'Lip Gloss', 'charm.land/lipgloss/v2',
         'Styling and layout. CSS-like styles (colors, padding, borders) that render to strings, plus Join/Place helpers to compose them.'),
    ]
    tiles = [
        ('cheatsheet.html', 'cheatsheet', 'core'), ('examples.html', '%d examples' % len(examples), 'shapes'),
        ('https://pkg.go.dev/charm.land/bubbletea/v2', 'bubbletea on pkg.go.dev', 'textures'),
        ('https://pkg.go.dev/charm.land/bubbles/v2', 'bubbles on pkg.go.dev', 'text'),
        ('https://pkg.go.dev/charm.land/lipgloss/v2', 'lipgloss on pkg.go.dev', 'models'),
        ('https://github.com/charmbracelet/bubbletea/tree/main/examples', 'official examples', 'audio'),
        ('https://github.com/charmbracelet/bubbletea/blob/main/UPGRADE_GUIDE_V2.md', 'v1 → v2 upgrade guide', 'shaders'),
    ]
    snippet = hl('''func (m model) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
    switch msg := msg.(type) {
    case tea.KeyPressMsg:
        if msg.String() == "q" {
            return m, tea.Quit           // a Cmd: "please quit"
        }
    case tea.WindowSizeMsg:
        m.width = msg.Width              // remember the size for View
    }
    var cmd tea.Cmd
    m.input, cmd = m.input.Update(msg)   // forward to a Bubbles component
    return m, cmd
}''')
    body = '''<div class="content">
<p class="tagline">A quick reference for building terminal apps in Go with <b>Bubble Tea</b>, <b>Bubbles</b> and <b>Lip Gloss</b> (v2).</p>
<div class="libs">%s</div>
<h2>the loop</h2>
<p>Bubble Tea follows the Elm architecture. The runtime owns the loop: it sends every event to <code>Update</code> as a
<code>Msg</code>, redraws with <code>View</code>, and runs any <code>Cmd</code> you return in the background. You never block
and never draw by hand.</p>
<div class="diagram">%s</div>
<pre class="snippet"><code>%s</code></pre>
<h2>learning resources</h2>
<div class="tiles">%s</div>
<h2>how this site is organized</h2>
<ul>
<li><b>cheatsheet</b>: every exported function of the three libraries, grouped by topic, one line each with a short
description (extracted with <code>go doc</code> from the exact versions in this repo's <code>go.mod</code>).</li>
<li><b>examples</b>: small, complete programs for the functions that only make sense together (Focus + Blink,
Tick loops, Batch vs Sequence, list + WindowSizeMsg + SetSize, FrameMsg for progress…), plus multi-component apps,
colored by module and rated by difficulty. Thumbnails are the real <code>View()</code> output.</li>
<li>Names in the cheatsheet that appear in an example link to the examples that use them, and each example links
back to the cheatsheet entries it uses.</li>
<li>Regenerate everything with <code>python3 docs/_tools/build.py</code>.</li>
</ul>
<h2>versions</h2>
<ul><li>charm.land/bubbletea/v2 %s</li><li>charm.land/bubbles/v2 %s</li><li>charm.land/lipgloss/v2 %s</li></ul>
</div>''' % (
        ''.join('<div class="lib-card %s"><h3>%s</h3><p>%s</p><code>%s</code></div>' % (c, t, html.escape(d), p) for c, t, p, d in lib_cards),
        LOOP_SVG, snippet,
        ''.join('<a class="tile %s" href="%s"%s>%s</a>' % (c, h, ' target="_blank"' if h.startswith('http') else '', t) for h, t, c in tiles),
        V['bubbletea'], V['bubbles'], V['lipgloss'])
    open(os.path.join(DOCS, 'index.html'), 'w').write(page('tui docs - Bubble Tea, Bubbles and Lip Gloss', body, 'about', V))


if __name__ == '__main__':
    main()
