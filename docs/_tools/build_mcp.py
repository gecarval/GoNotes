#!/usr/bin/env python3
"""Regenerate docs/mcp/: cheatsheet, examples gallery and example pages for the MCP Go SDK.

Usage (from the repository root):

    python3 docs/_tools/build_mcp.py                 # sources come from docs/mcp/examples/*.html
    python3 docs/_tools/build_mcp.py --src DIR       # sources come from DIR/<name>/main.go
    python3 docs/_tools/build_mcp.py --no-shots      # keep the existing transcripts

What it does:
  1. Creates a temporary Go module (outside the repo) that requires the SDK at
     SDK_VERSION, so this repo's go.mod is never touched.
  2. Runs `go doc -all` for the SDK packages and builds the cheatsheet.
  3. Runs `go vet` and `gofmt -l` on every example, then records its real output:
     stdio servers are driven by a small demo client (HARNESS below) that runs the
     operations listed in DEMOS; the other examples are run as they are.
  4. Writes docs/mcp/{index,cheatsheet,examples}.html and docs/mcp/examples/<name>.html.

No .go file is ever written inside the repository: example code lives in the HTML
pages (<script id="rawsrc">) and in the temporary module while building.
Shared pieces (ANSI -> HTML, Go highlighting, CSS, examples.js) come from build.py
and docs/common/. Needs: go, python3 and network access the first time (go get).
"""
import argparse, glob, html, json, os, re, subprocess, sys, tempfile

sys.dont_write_bytecode = True  # importing build.py must not leave __pycache__ in the repo
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build import ansi_to_html, hl, short, stars, anchor  # noqa: E402  (shared with the TUI docs)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
DOCS = os.path.join(ROOT, 'docs')
SITE = os.path.join(DOCS, 'mcp')
SDK = 'github.com/modelcontextprotocol/go-sdk'
SDK_VERSION = 'v1.9.0'


def go(*args, cwd, env=None, timeout=900):
    return subprocess.run(['go', *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


# ----------------------------------------------------------------------------
# API extraction with go doc (generic signatures can span several lines)
# ----------------------------------------------------------------------------
SIG = re.compile(r'^func (?:\((?P<rv>\w+) (?P<rt>\*?[\w]+)(?:\[\w+\])?\) )?(?P<name>\w+)(?P<rest>.*)$')


def join_signatures(text):
    out, buf = [], None
    for line in text.split('\n'):
        if buf is not None:
            buf += ' ' + line.strip()
            if line.startswith(')'):  # go doc puts the closing paren of a long signature on its own line
                out.append(re.sub(r'\(\s+', '(', re.sub(r',\s*\)', ')', buf)))
                buf = None
            continue
        if line.startswith('func ') and line.rstrip().endswith('('):
            buf = line.rstrip()
            continue
        out.append(line)
    return '\n'.join(out)


def api(pkg, cwd):
    text = join_signatures(go('doc', '-all', pkg, cwd=cwd).stdout)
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
    # Noise: JSON (un)marshalers and the progress-token accessors that every *Params type has.
    return [it for it in items if it['name'] not in ('MarshalJSON', 'UnmarshalJSON', 'GetProgressToken', 'SetProgressToken')]


def R(*names):
    rx = re.compile('^(%s)$' % '|'.join(names))
    return lambda it: bool(rx.match(it['name']))


def nor(it): return it['rt'] == ''
def recv(*types): return lambda it: it['rt'] in types
def AND(*fs): return lambda it: all(f(it) for f in fs)
def OR(*fs): return lambda it: any(f(it) for f in fs)


IS_TRANSPORT = OR(lambda i: i['rt'].endswith('Transport') or i['rt'].endswith('Transports'),
                  R('NewInMemoryTransports', 'NewStreamableHTTPHandler', 'NewSSEHandler', 'NewMemoryEventStore'),
                  recv('StreamableHTTPHandler', 'SSEHandler', 'MemoryEventStore'))

# Sections of the cheatsheet. Each item of a package lands in the first group whose predicate matches.
MODULES = [
    dict(id='server', title='server', sub='mcp.NewServer · features · sessions', color='core', pkg='mcp', groups=[
        ('Server: create it, register tools / resources / prompts, run it', OR(R('NewServer', 'AddTool'), recv('Server'))),
        ('ServerSession: one connected client (call it back, notify it)', recv('ServerSession')),
        ('ServerRequest: what every handler receives (req.Session, req.Params, req.Extra)', recv('ServerRequest')),
        ('Logging to the client with log/slog', OR(R('NewLoggingHandler'), recv('LoggingHandler'))),
        ('Errors with a meaning in the protocol', R('ResourceNotFoundError', 'URLElicitationRequiredError', 'ParseURLElicitationRequiredError')),
        ('Capabilities and custom methods', OR(recv('ServerCapabilities'), R('AddReceivingCustomMethod', 'AddSendingCustomMethod'))),
    ]),
    dict(id='client', title='client', sub='mcp.NewClient · ClientSession', color='shapes', pkg='mcp', groups=[
        ('Client: create it, then Connect to get a session', OR(R('NewClient'), recv('Client'))),
        ('ClientSession: call the server', recv('ClientSession')),
        ('ClientRequest: what client handlers receive', recv('ClientRequest')),
        ('Capabilities and custom methods', OR(recv('ClientCapabilities'), R('CallCustomMethod'))),
    ]),
    dict(id='transport', title='transports', sub='stdio · command · in-memory · streamable HTTP · SSE', color='textures', pkg='mcp', groups=[
        ('Transports: Connect is called for you by Server.Run / Connect and Client.Connect', AND(IS_TRANSPORT, lambda i: i['name'] in ('Connect', 'NewInMemoryTransports'))),
        ('HTTP: serve MCP from a net/http server', AND(IS_TRANSPORT, lambda i: 'HTTP' in i['name'] + i['rt'] or 'SSE' in i['name'] + i['rt'] or i['name'] == 'SupportsProtocolVersion')),
        ('Resumable streams (event store)', AND(IS_TRANSPORT, lambda i: True)),
    ]),
    dict(id='protocol', title='protocol types', sub='results · content · annotations · meta', color='text', pkg='mcp', groups=[
        ('Results that may need more client input (multi round trip)', R('NeedsInput', 'GetError', 'SetError')),
        ('Protocol helpers', R('HasParams', 'SupportedProtocolVersions')),
        ('Annotations, meta and caching', recv('Annotations', 'Meta', 'Cacheable', 'Event')),
        ('Other', lambda i: True),
    ]),
    dict(id='extra', title='jsonrpc · auth · oauthex', sub='low-level ids, OAuth helpers', color='models', pkg=None, groups=None),
]
EXTRA_PKGS = [('jsonrpc', SDK + '/jsonrpc'), ('auth', SDK + '/auth'), ('oauthex', SDK + '/oauthex')]
PKGS = [('mcp', SDK + '/mcp')] + EXTRA_PKGS
IMPORT_IDS = {path: pid for pid, path in PKGS}
EX_ONLY = {'apps': dict(id='apps', color='apps')}
EX_MODULE = [('app_', 'apps'), ('server_', 'server'), ('client_', 'client'), ('transport_', 'transport')]
ORDER = ['server', 'client', 'transport', 'apps']
MOD_SHORT = {'server': 'server', 'client': 'client', 'transport': 'transports', 'apps': 'complete servers'}
SKIP_METHODS = {'String', 'Error', 'Write', 'Lock', 'Unlock', 'Wait'}

# ----------------------------------------------------------------------------
# demo scripts for the stdio servers (run by HARNESS)
# ----------------------------------------------------------------------------
def C(name, args=None, **kw): return dict(op='call', name=name, args=args, **kw)


DEMOS = {
    'server_hello': [dict(op='tools'), C('greet', {'name': 'Ada'})],
    'server_tool_schema': [dict(op='tools'), C('forecast', {'city': 'lisbon', 'days': 2}),
                           C('forecast', {'city': 'oslo', 'units': 'fahrenheit'})],
    'server_tool_errors': [dict(op='tools'), C('divide', {'a': 1, 'b': 4}), C('divide', {'a': 1, 'b': 0}),
                           C('divide', {'a': 'one', 'b': 2}), C('multiply', {'a': 2, 'b': 3})],
    'server_tool_annotations': [dict(op='tools'), C('read_file', {'path': 'main.go'})],
    'server_low_level_tool': [dict(op='tools'), C('echo_fields', {'fields': {'name': 'ada', 'lang': 'go'}}),
                              C('echo_fields', {'fields': 'oops'})],
    'server_instructions': [dict(op='tools'), C('add_todo', {'item': 'buy milk'}), C('add_todo', {'item': 'write docs'})],
    'server_resources': [dict(op='resources'), dict(op='read', uri='docs://readme'), dict(op='read', uri='docs://missing')],
    'server_resource_templates': [dict(op='templates'), dict(op='read', uri='users://1'), dict(op='read', uri='users://9')],
    'server_prompts': [dict(op='prompts'), dict(op='prompt', name='code_review', args={'language': 'Go'}),
                       dict(op='prompt', name='code_review', args={'language': 'Go', 'focus': 'error handling'})],
    'server_content_types': [C('weekly_report')],
    'server_progress': [C('index', {'files': 4}, progress=True), C('index', {'files': 2})],
    'server_logging': [dict(op='level', level='info'), C('deploy', {'service': 'api'}),
                       dict(op='level', level='debug'), C('deploy', {'service': 'web'})],
    'server_elicitation': [dict(op='answer', answer={'quantity': 2, 'express': True}), C('order', {'item': 'coffee beans'})],
    'server_sampling': [C('summarize', {'text': 'Go is an open source programming language that makes it simple to build '
                                                'secure, scalable systems. It compiles fast and ships one static binary.'})],
    'server_roots': [C('workspaces')],
    'server_completion': [dict(op='prompts'), dict(op='complete', name='translate', value='s'),
                          dict(op='complete', name='translate', value='po'),
                          dict(op='prompt', name='translate', args={'language': 'portuguese'})],
    'server_middleware': [C('stats'), C('shutdown'), C('stats')],
    'server_dynamic_tools': [dict(op='tools'), C('login', {'password': 'guess'}), C('login', {'password': 'hunter2'}),
                             dict(op='tools'), C('purge_cache')],
    'server_subscriptions': [dict(op='read', uri='counter://value'), dict(op='subscribe', uri='counter://value'),
                             C('increment'), dict(op='read', uri='counter://value'),
                             dict(op='unsubscribe', uri='counter://value'), C('increment')],
    'app_notes': [dict(op='tools'), C('search_notes', {'query': 'go'}),
                  C('add_note', {'title': 'ideas', 'body': 'FTS5 search for GoNotes'}), C('add_note', {'title': ' ', 'body': 'x'}),
                  dict(op='read', uri='note://3'), dict(op='prompt', name='summarize_notes', args={})],
}

HARNESS = r'''// Demo client used by build_mcp.py: starts an example server over stdio,
// runs a JSON script of operations and prints an ANSI-colored transcript.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

const (
	dim   = "\x1b[2m"
	bold  = "\x1b[1m"
	cyan  = "\x1b[36m"
	green = "\x1b[32m"
	yel   = "\x1b[33m"
	red   = "\x1b[31m"
	mag   = "\x1b[35m"
	blue  = "\x1b[34m"
	reset = "\x1b[0m"
)

type op struct {
	Op       string         `json:"op"`
	Name     string         `json:"name"`
	URI      string         `json:"uri"`
	Args     map[string]any `json:"args"`
	Level    string         `json:"level"`
	Value    string         `json:"value"`
	Progress bool           `json:"progress"`
	Answer   map[string]any `json:"answer"`
}

var mu sync.Mutex

func say(format string, a ...any) {
	mu.Lock()
	defer mu.Unlock()
	fmt.Printf(format+"\n", a...)
}

func compact(v any) string {
	b, _ := json.Marshal(v)
	s := string(b)
	if len(s) > 150 {
		s = s[:147] + "..."
	}
	return s
}

func content(cs []mcp.Content) {
	for _, c := range cs {
		switch c := c.(type) {
		case *mcp.TextContent:
			lines := strings.Split(c.Text, "\n")
			for i, l := range lines {
				p := "  " + green + "text " + reset
				if i > 0 {
					p = "       "
				}
				say("%s%s", p, l)
			}
		case *mcp.ImageContent:
			say("  %simage%s %s, %d bytes", mag, reset, c.MIMEType, len(c.Data))
		case *mcp.AudioContent:
			say("  %saudio%s %s, %d bytes", mag, reset, c.MIMEType, len(c.Data))
		case *mcp.EmbeddedResource:
			say("  %sresource%s %s (%s) %q", mag, reset, c.Resource.URI, c.Resource.MIMEType, c.Resource.Text)
		case *mcp.ResourceLink:
			say("  %slink%s %s %q %s", mag, reset, c.URI, c.Name, c.MIMEType)
		default:
			say("  %s", compact(c))
		}
	}
}

// typeName turns a JSON schema into a short Go-like type: string, []object, ...
func typeName(p map[string]any) string {
	t := "any"
	switch v := p["type"].(type) {
	case string:
		t = v
	case []any: // ["null", "array"] for a nil-able slice
		for _, x := range v {
			if x != "null" {
				t = fmt.Sprint(x)
			}
		}
	}
	if t == "array" {
		items, _ := p["items"].(map[string]any)
		return "[]" + typeName(items)
	}
	return t
}

func schemaArgs(s any) string {
	m, _ := s.(map[string]any)
	if t, ok := m["type"].(string); ok && t != "object" {
		return typeName(m)
	}
	props, _ := m["properties"].(map[string]any)
	req := map[string]bool{}
	if r, ok := m["required"].([]any); ok {
		for _, x := range r {
			req[fmt.Sprint(x)] = true
		}
	}
	names := make([]string, 0, len(props))
	for k := range props {
		names = append(names, k)
	}
	sort.Strings(names)
	var parts []string
	for _, k := range names {
		p, _ := props[k].(map[string]any)
		t := typeName(p)
		star := ""
		if req[k] {
			star = "*"
		}
		parts = append(parts, k+star+": "+t)
	}
	return strings.Join(parts, ", ")
}

func outputShape(s any) string {
	if m, _ := s.(map[string]any); m["type"] == "object" {
		return "{" + schemaArgs(s) + "}"
	}
	m, _ := s.(map[string]any)
	return typeName(m)
}

func main() {
	var ops []op
	if err := json.Unmarshal([]byte(os.Getenv("DEMO_SCRIPT")), &ops); err != nil {
		fmt.Println("bad script:", err)
		os.Exit(1)
	}
	answer := map[string]any{}
	for _, o := range ops {
		if o.Op == "answer" {
			answer = o.Answer
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()

	var stderr bytes.Buffer
	cmd := exec.Command(os.Args[1])
	cmd.Stderr = &stderr
	name := os.Args[2]

	client := mcp.NewClient(&mcp.Implementation{Name: "demo-client", Version: "v1.0.0"}, &mcp.ClientOptions{
		LoggingMessageHandler: func(ctx context.Context, r *mcp.LoggingMessageRequest) {
			say("  %s← log %s%s [%s] %s", yel, r.Params.Level, reset, r.Params.Logger, compact(r.Params.Data))
		},
		ProgressNotificationHandler: func(ctx context.Context, r *mcp.ProgressNotificationClientRequest) {
			say("  %s← progress%s %v/%v %s", yel, reset, r.Params.Progress, r.Params.Total, r.Params.Message)
		},
		ToolListChangedHandler: func(ctx context.Context, r *mcp.ToolListChangedRequest) {
			say("  %s← notifications/tools/list_changed%s", yel, reset)
		},
		ResourceUpdatedHandler: func(ctx context.Context, r *mcp.ResourceUpdatedNotificationRequest) {
			say("  %s← notifications/resources/updated%s %s", yel, reset, r.Params.URI)
		},
		ElicitationHandler: func(ctx context.Context, r *mcp.ElicitRequest) (*mcp.ElicitResult, error) {
			say("  %s← input request: elicitation%s %q", blue, reset, r.Params.Message)
			say("    %sform: %s%s", dim, schemaArgs(r.Params.RequestedSchema), reset)
			say("    %suser answers: accept %s%s", dim, compact(answer), reset)
			return &mcp.ElicitResult{Action: "accept", Content: answer}, nil
		},
		CreateMessageHandler: func(ctx context.Context, r *mcp.CreateMessageRequest) (*mcp.CreateMessageResult, error) {
			say("  %s← input request: sampling%s system=%q maxTokens=%d", blue, reset, r.Params.SystemPrompt, r.Params.MaxTokens)
			say("    %sclient's model answers%s", dim, reset)
			return &mcp.CreateMessageResult{Model: "client-model", Role: "assistant",
				Content: &mcp.TextContent{Text: "Go is a small, fast language for servers."}}, nil
		},
	})
	client.AddRoots(&mcp.Root{Name: "project", URI: "file:///home/you/project"}, &mcp.Root{Name: "notes", URI: "file:///home/you/notes"})

	say("%s$ demo client ⇄ ./%s  (stdio)%s", dim, name, reset)
	session, err := client.Connect(ctx, &mcp.CommandTransport{Command: cmd}, nil)
	if err != nil {
		say("%sconnect failed: %v%s", red, err, reset)
		os.Exit(1)
	}
	ir := session.InitializeResult()
	var caps []string
	if ir.Capabilities.Tools != nil {
		caps = append(caps, "tools")
	}
	if ir.Capabilities.Resources != nil {
		c := "resources"
		if ir.Capabilities.Resources.Subscribe {
			c += "(subscribe)"
		}
		caps = append(caps, c)
	}
	if ir.Capabilities.Prompts != nil {
		caps = append(caps, "prompts")
	}
	if ir.Capabilities.Completions != nil {
		caps = append(caps, "completions")
	}
	if ir.Capabilities.Logging != nil {
		caps = append(caps, "logging")
	}
	title := ""
	if ir.ServerInfo.Title != "" {
		title = " \"" + ir.ServerInfo.Title + "\""
	}
	say("%sconnect%s → %s%s%s%s %s  [%s]  %sprotocol %s%s", cyan, reset, bold, ir.ServerInfo.Name, reset, title, ir.ServerInfo.Version, strings.Join(caps, " "), dim, ir.ProtocolVersion, reset)
	if ir.Instructions != "" {
		say("  %sinstructions:%s %s", dim, reset, ir.Instructions)
	}

	for _, o := range ops {
		switch o.Op {
		case "tools":
			res, err := session.ListTools(ctx, nil)
			if err != nil {
				say("  %serror%s %v", red, reset, err)
				continue
			}
			say("%stools/list%s → %d tool(s)", cyan, reset, len(res.Tools))
			for _, t := range res.Tools {
				extra := ""
				if t.Title != "" {
					extra += " " + dim + "\"" + t.Title + "\"" + reset
				}
				if a := t.Annotations; a != nil {
					var h []string
					if a.ReadOnlyHint {
						h = append(h, "readOnly")
					} else if a.DestructiveHint == nil || *a.DestructiveHint {
						h = append(h, "destructive")
					}
					if a.IdempotentHint {
						h = append(h, "idempotent")
					}
					if a.OpenWorldHint != nil && !*a.OpenWorldHint {
						h = append(h, "closedWorld")
					}
					extra += " " + mag + "[" + strings.Join(h, " ") + "]" + reset
				}
				say("  %s%s%s(%s)%s  %s%s%s", bold, t.Name, reset, schemaArgs(t.InputSchema), extra, dim, t.Description, reset)
				if t.OutputSchema != nil {
					say("    %s→ output: %s%s", dim, outputShape(t.OutputSchema), reset)
				}
			}
		case "call":
			params := &mcp.CallToolParams{Name: o.Name, Arguments: o.Args}
			if o.Progress {
				params.SetProgressToken("tok-1")
			}
			args := compact(o.Args)
			if o.Args == nil {
				args = "{}"
			}
			if o.Progress {
				args += dim + "  (progressToken tok-1)" + reset
			}
			say("%stools/call%s %s%s%s %s", cyan, reset, bold, o.Name, reset, args)
			res, err := session.CallTool(ctx, params)
			time.Sleep(100 * time.Millisecond)
			if err != nil {
				say("  %sprotocol error%s %v", red, reset, err)
				continue
			}
			if res.IsError {
				say("  %sisError: true%s", red, reset)
			}
			if res.StructuredContent != nil {
				say("  %sstructured%s %s", green, reset, compact(res.StructuredContent))
				continue
			}
			content(res.Content)
		case "resources":
			res, err := session.ListResources(ctx, nil)
			if err != nil {
				say("  %serror%s %v", red, reset, err)
				continue
			}
			say("%sresources/list%s → %d resource(s)", cyan, reset, len(res.Resources))
			for _, r := range res.Resources {
				say("  %s%s%s  %s %s%s %s%s", bold, r.URI, reset, r.Name, dim, r.MIMEType, r.Description, reset)
			}
		case "templates":
			res, err := session.ListResourceTemplates(ctx, nil)
			if err != nil {
				say("  %serror%s %v", red, reset, err)
				continue
			}
			say("%sresources/templates/list%s → %d template(s)", cyan, reset, len(res.ResourceTemplates))
			for _, r := range res.ResourceTemplates {
				say("  %s%s%s  %s %s%s%s", bold, r.URITemplate, reset, r.Name, dim, r.Description, reset)
			}
		case "read":
			say("%sresources/read%s %s", cyan, reset, o.URI)
			res, err := session.ReadResource(ctx, &mcp.ReadResourceParams{URI: o.URI})
			if err != nil {
				say("  %sprotocol error%s %v", red, reset, err)
				continue
			}
			for _, c := range res.Contents {
				for i, l := range strings.Split(c.Text, "\n") {
					p := "  " + green + c.MIMEType + reset + " "
					if i > 0 {
						p = "  " + strings.Repeat(" ", len(c.MIMEType)+1)
					}
					say("%s%s", p, l)
				}
			}
		case "prompts":
			res, err := session.ListPrompts(ctx, nil)
			if err != nil {
				say("  %serror%s %v", red, reset, err)
				continue
			}
			say("%sprompts/list%s → %d prompt(s)", cyan, reset, len(res.Prompts))
			for _, p := range res.Prompts {
				var as []string
				for _, a := range p.Arguments {
					s := a.Name
					if a.Required {
						s += "*"
					}
					as = append(as, s)
				}
				say("  %s%s%s(%s)  %s%s%s", bold, p.Name, reset, strings.Join(as, ", "), dim, p.Description, reset)
			}
		case "prompt":
			sargs := map[string]string{}
			for k, v := range o.Args {
				sargs[k] = fmt.Sprint(v)
			}
			say("%sprompts/get%s %s%s%s %s", cyan, reset, bold, o.Name, reset, compact(sargs))
			res, err := session.GetPrompt(ctx, &mcp.GetPromptParams{Name: o.Name, Arguments: sargs})
			if err != nil {
				say("  %sprotocol error%s %v", red, reset, err)
				continue
			}
			for _, m := range res.Messages {
				if t, ok := m.Content.(*mcp.TextContent); ok {
					for i, l := range strings.Split(strings.TrimRight(t.Text, "\n"), "\n") {
						p := "  " + green + string(m.Role) + reset + " "
						if i > 0 {
							p = "  " + strings.Repeat(" ", len(m.Role)+1)
						}
						say("%s%s", p, l)
					}
				}
			}
		case "complete":
			say("%scompletion/complete%s prompt %s, %s=%q", cyan, reset, o.Name, "language", o.Value)
			res, err := session.Complete(ctx, &mcp.CompleteParams{
				Ref:      &mcp.CompleteReference{Type: "ref/prompt", Name: o.Name},
				Argument: mcp.CompleteParamsArgument{Name: "language", Value: o.Value},
			})
			if err != nil {
				say("  %sprotocol error%s %v", red, reset, err)
				continue
			}
			say("  %svalues%s %s", green, reset, compact(res.Completion.Values))
		case "level":
			say("%slogging/setLevel%s %s", cyan, reset, o.Level)
			if err := session.SetLoggingLevel(ctx, &mcp.SetLoggingLevelParams{Level: mcp.LoggingLevel(o.Level)}); err != nil {
				say("  %serror%s %v", red, reset, err)
			}
		case "subscribe":
			say("%sresources/subscribe%s %s", cyan, reset, o.URI)
			if err := session.Subscribe(ctx, &mcp.SubscribeParams{URI: o.URI}); err != nil {
				say("  %serror%s %v", red, reset, err)
			}
			time.Sleep(200 * time.Millisecond)
		case "unsubscribe":
			say("%sresources/unsubscribe%s %s", cyan, reset, o.URI)
			if err := session.Unsubscribe(ctx, &mcp.UnsubscribeParams{URI: o.URI}); err != nil {
				say("  %serror%s %v", red, reset, err)
			}
			time.Sleep(200 * time.Millisecond)
		case "note":
			say("%s# %s%s", dim, o.Value, reset)
		}
	}
	session.Close()
	if s := strings.TrimSpace(stderr.String()); s != "" {
		say("%sserver stderr:%s", dim, reset)
		for _, l := range strings.Split(s, "\n") {
			say("  %s%s%s", dim, l, reset)
		}
	}
}
'''


# ----------------------------------------------------------------------------
# example sources, analysis and transcripts
# ----------------------------------------------------------------------------
def sources_from_html():
    srcs = {}
    for f in sorted(glob.glob(os.path.join(SITE, 'examples', '*.html'))):
        m = re.search(r'<script type="text/plain" id="rawsrc">(.*?)</script>', open(f).read(), re.S)
        if m:
            srcs[os.path.basename(f)[:-5]] = m.group(1).replace('<\\/script', '</script')
    return srcs


def sources_from_dir(d):
    return {name: open(os.path.join(d, name, 'main.go')).read()
            for name in sorted(os.listdir(d)) if os.path.isfile(os.path.join(d, name, 'main.go'))}


def make_module(srcs, tmp, env):
    open(os.path.join(tmp, 'go.mod'), 'w').write('module examples\n\ngo 1.25\n')
    for name, src in srcs.items():
        os.makedirs(os.path.join(tmp, 'ex', name), exist_ok=True)
        open(os.path.join(tmp, 'ex', name, 'main.go'), 'w').write(src)
    os.makedirs(os.path.join(tmp, 'harness'), exist_ok=True)
    open(os.path.join(tmp, 'harness', 'main.go'), 'w').write(HARNESS)
    for args in (('get', SDK + '@' + SDK_VERSION), ('mod', 'tidy')):
        r = go(*args, cwd=tmp, env=env)
        if r.returncode != 0:
            sys.exit('go %s failed:\n%s' % (' '.join(args), r.stderr))


def vet(tmp, env):
    r = go('vet', './...', cwd=tmp, env=env, timeout=1200)
    if r.returncode != 0:
        sys.exit('go vet failed:\n' + r.stderr)
    r = subprocess.run(['gofmt', '-l', '.'], cwd=tmp, capture_output=True, text=True)
    if r.stdout.strip():
        sys.exit('gofmt would change:\n' + r.stdout)


def transcript(tmp, name, env):
    binp = os.path.join(tmp, 'bin', name)
    r = go('build', '-o', binp, './ex/' + name, cwd=tmp, env=env)
    if r.returncode != 0:
        print('  build failed:', name, r.stderr[-300:])
        return ''
    if name in DEMOS:
        cmd, e = [os.path.join(tmp, 'bin', 'harness'), binp, name], dict(env, DEMO_SCRIPT=json.dumps(DEMOS[name]))
    else:
        cmd, e = [binp], env
    try:
        r = subprocess.run(cmd, cwd=tmp, env=e, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        print('  timeout:', name)
        return ''
    out = r.stdout
    if name not in DEMOS:
        out = '\x1b[2m$ go run .\x1b[0m\n' + out + (r.stderr and '\x1b[2m' + r.stderr + '\x1b[0m')
    # Tidy values that change on every run so the pages are stable.
    out = re.sub(r'127\.0\.0\.1:\d+', '127.0.0.1:PORT', out)
    out = re.sub(r'pid \d+', 'pid N', out)
    out = re.sub(r'(\s)\d+(?:\.\d+)?(?:µs|ms|s)( err=)', r'\1Xms\2', out)
    out = re.sub(r',?"time":"[^"]*"', '', out)
    out = re.sub(r' ?time:\S+?(?=[\] ])', '', out)
    out = re.sub(r'\d{4}/\d\d/\d\d \d\d:\d\d:\d\d ', '', out)
    return out


def analyze(src, api_names):
    block = src.split('import (', 1)[1].split(')', 1)[0] if 'import (' in src else ''
    imports = {}
    for m in re.finditer(r'^\s*(?:(\w+)\s+)?"([^"]+)"', block, re.M):
        if m.group(2) in IMPORT_IDS:
            imports[m.group(1) or m.group(2).rsplit('/', 1)[-1]] = IMPORT_IDS[m.group(2)]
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
        if before in imports or name in SKIP_METHODS:
            continue
        for pid in dict.fromkeys(imports.values()):
            if name in api_names.get(pid, ()):
                add('%s.%s' % (pid, name))
    return used


def parse_header(src):
    lines = []
    for l in src.splitlines():
        if not l.startswith('//'):
            break
        lines.append(l[2:].strip())
    lib, _, name = lines[0].partition(' example - ')
    stars_ = re.search(r'\[([★☆]+)\]', '\n'.join(lines)).group(1)
    desc, run = [], ''
    for l in lines[3:]:
        if l.startswith('Example complexity'):
            continue
        if l.startswith(('Connect:', 'Run:')):
            run = l
            continue
        desc.append(l)
    return dict(lib=lib, short=name, stars=stars_.count('★'), desc=' '.join(desc).strip(), keys=run)


# ----------------------------------------------------------------------------
# hand-written cheatsheet boxes
# ----------------------------------------------------------------------------
STRUCTS = r'''// ---- who you are (sent in initialize) ----
mcp.Implementation{Name: "notes", Title: "My notes", Version: "v1.0.0"}

// ---- server options (all optional, nil is fine) ----
&mcp.ServerOptions{
    Instructions:      "when to use these tools",   // added to the model's context
    CompletionHandler: complete,                    // enables completion/complete
    SubscribeHandler:  sub, UnsubscribeHandler: unsub,
    InitializedHandler, RootsListChangedHandler, ProgressNotificationHandler,
    PageSize: 1000, KeepAlive: 30 * time.Second, Logger: slog.Default(),
}

// ---- client options: handlers for what the server sends ----
&mcp.ClientOptions{
    ElicitationHandler:    func(ctx, *mcp.ElicitRequest) (*mcp.ElicitResult, error),
    CreateMessageHandler:  func(ctx, *mcp.CreateMessageRequest) (*mcp.CreateMessageResult, error),
    LoggingMessageHandler, ProgressNotificationHandler,
    ToolListChangedHandler, PromptListChangedHandler,
    ResourceListChangedHandler, ResourceUpdatedHandler,
}

// ---- tools ----
&mcp.Tool{Name: "add_note", Title: "Add note", Description: "for the model",
    InputSchema: nil,  // AddTool infers it from In; set it for Server.AddTool
    OutputSchema: nil, // inferred from Out (structured output)
    Annotations: &mcp.ToolAnnotations{ReadOnlyHint, DestructiveHint *bool,
        IdempotentHint, OpenWorldHint *bool, Title}}
type ToolHandlerFor[In, Out any] func(ctx, *mcp.CallToolRequest, In) (*mcp.CallToolResult, Out, error)
type ToolHandler func(ctx, *mcp.CallToolRequest) (*mcp.CallToolResult, error) // raw: req.Params.Arguments
&mcp.CallToolResult{Content: []mcp.Content{...}, StructuredContent: v, IsError: true,
    InputRequests: mcp.InputRequestMap{...}} // "ask the client first" (see methods box)

// ---- content blocks (results, prompt messages, sampling) ----
&mcp.TextContent{Text: "hi"}
&mcp.ImageContent{MIMEType: "image/png", Data: pngBytes}   // raw bytes, base64 on the wire
&mcp.AudioContent{MIMEType: "audio/wav", Data: wavBytes}
&mcp.EmbeddedResource{Resource: &mcp.ResourceContents{URI, MIMEType, Text | Blob}}
&mcp.ResourceLink{URI: "note://3", Name: "note 3", MIMEType: "text/plain"}

// ---- resources and prompts ----
&mcp.Resource{URI: "docs://readme", Name: "readme", MIMEType: "text/markdown"}
&mcp.ResourceTemplate{URITemplate: "users://{id}", Name: "user"}  // RFC 6570
type ResourceHandler func(ctx, *mcp.ReadResourceRequest) (*mcp.ReadResourceResult, error)
&mcp.ReadResourceResult{Contents: []*mcp.ResourceContents{{URI, MIMEType, Text}}}
&mcp.Prompt{Name: "review", Arguments: []*mcp.PromptArgument{{Name: "lang", Required: true}}}
type PromptHandler func(ctx, *mcp.GetPromptRequest) (*mcp.GetPromptResult, error)
&mcp.GetPromptResult{Messages: []*mcp.PromptMessage{{Role: "user", Content: &mcp.TextContent{}}}}

// ---- transports ----
&mcp.StdioTransport{}                                   // server: os.Stdin / os.Stdout
&mcp.CommandTransport{Command: exec.Command("./srv")}   // client: start a stdio server
serverT, clientT := mcp.NewInMemoryTransports()         // tests, same process
mcp.NewStreamableHTTPHandler(getServer, &mcp.StreamableHTTPOptions{Stateless, JSONResponse})
&mcp.StreamableClientTransport{Endpoint: "http://localhost:8080/mcp"}
&mcp.LoggingTransport{Transport: t, Writer: os.Stderr}  // print every JSON-RPC message'''

METHODS = r'''// ---- JSON-RPC method        Go side (server registers, client calls) ----
// server/discover            Client.Connect (automatic; "initialize" before 2026-07-28)
// tools/list                 cs.ListTools  · cs.Tools (iterator)
// tools/call                 cs.CallTool   ← mcp.AddTool / s.AddTool
// resources/list             cs.ListResources · cs.Resources
// resources/templates/list   cs.ListResourceTemplates
// resources/read             cs.ReadResource ← s.AddResource / AddResourceTemplate
// resources/subscribe        cs.Subscribe  ← ServerOptions.SubscribeHandler
// prompts/list, prompts/get  cs.ListPrompts, cs.GetPrompt ← s.AddPrompt
// completion/complete        cs.Complete   ← ServerOptions.CompletionHandler
// logging/setLevel           cs.SetLoggingLevel
// subscriptions/listen       opened by the client for notifications (2026-07-28)
// ping                       cs.Ping / ss.Ping

// ---- server needs input from the client (protocol 2026-07-28, SEP-2322) ----
// return &mcp.CallToolResult{InputRequests: mcp.InputRequestMap{"id": ask}}
//   ask = &mcp.ElicitParams{...}          → ClientOptions.ElicitationHandler
//   ask = &mcp.CreateMessageParams{...}   → CreateMessageHandler   (deprecated)
//   ask = &mcp.ListRootsParams{}          → Client.AddRoots        (deprecated)
// the Go client answers and retries the call; read the answer with
//   req.Params.InputResponses["id"].(*mcp.ElicitResult)
//   (sampling → *mcp.CreateMessageWithToolsResult, roots → *mcp.ListRootsResult)
// older protocol versions: ss.Elicit / ss.CreateMessage / ss.ListRoots mid-call
//   (check req.ProtocolVersion() < "2026-07-28")

// ---- server → client notifications ----
// notifications/progress     ss.NotifyProgress(token from req.Params.GetProgressToken())
// notifications/message      mcp.NewLoggingHandler(ss, nil) (slog)      (deprecated)
// notifications/*/list_changed  sent by AddTool / RemoveTools / AddPrompt ...
// notifications/resources/updated  s.ResourceUpdated(ctx, &{URI})

// ---- input schema from struct tags (mcp.AddTool) ----
type In struct {
    Query string   `json:"query" jsonschema:"what to search for"` // required
    Limit int      `json:"limit,omitempty"`                       // optional
    Tags  []string `json:"tags,omitempty"`                        // array of string
    Since *string  `json:"since"`                                 // pointer: optional
    skip  int                                                     // unexported: ignored
}
// use `json:"-"` to hide a field; struct{} means "no arguments"

// ---- rules of thumb ----
// stdio server: never write to stdout (it is the protocol); log to stderr
// tool failed? return an error from the handler -> isError result the model sees
// bad request / unknown resource? protocol error (mcp.ResourceNotFoundError)
// test servers with mcp.NewInMemoryTransports, inspect with the MCP Inspector:
//   npx @modelcontextprotocol/inspector ./yourserver'''


# ----------------------------------------------------------------------------
# page chrome (matches docs/common/main.css)
# ----------------------------------------------------------------------------
def header(active, root=''):
    links = [('index.html', 'about'), ('examples.html', 'examples'), ('cheatsheet.html', 'cheatsheet')]
    menu = ''.join('<a %shref="%s%s">%s</a>' % ('id="active" ' if t == active else '', root, h, t) for h, t in links)
    ext = ('<a href="%s../index.html">tui docs</a>'
           '<a href="https://pkg.go.dev/github.com/modelcontextprotocol/go-sdk/mcp" target="_blank">pkg.go.dev</a>'
           '<a href="https://github.com/modelcontextprotocol/go-sdk" target="_blank">github</a>' % root)
    return '''<div class="header-container"><div class="header">
  <a id="logo" href="%sindex.html" title="mcp docs"><span>mcp docs</span></a>
  <div class="nav-container">
    <button class="btn-dark" onclick="toggleDarkMode()" title="switch light / dark theme">◐ theme</button>
    <div class="menu">%s%s</div>
  </div>
</div></div>''' % (root, menu, ext)


def page(title, body, active, root='', scripts=''):
    foot = ('<div class="footer"><p>MCP Go SDK %s — unofficial quick reference built for GoNotes. '
            'APIs extracted with <code>go doc</code>; every example compiles and its output is real. '
            'SDK © the Model Context Protocol authors, MIT license.</p></div>' % SDK_VERSION)
    return '''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%s</title>
<link rel="stylesheet" href="%s../common/main.css">
<style>#logo span::after { content: "Model Context Protocol · Go SDK"; }</style>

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


def sig_prefix(pkgid, it):
    if it['rt']:
        rt = it['rt'] if pkgid == 'mcp' else pkgid + '.' + it['rt']
        return 'func (%s %s%s) ' % (it['rv'], '*' if it['ptr'] else '', rt)
    return 'func %s.' % pkgid


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', help='directory with <name>/main.go (default: read from docs/mcp/examples/*.html)')
    ap.add_argument('--no-shots', action='store_true', help='reuse the transcripts already in the pages')
    args = ap.parse_args()

    srcs = sources_from_dir(args.src) if args.src else sources_from_html()
    if not srcs:
        sys.exit('no example sources found')
    old_shots = {}
    for name in srcs:
        f = os.path.join(SITE, 'examples', name + '.html')
        if os.path.exists(f):
            m = re.search(r'<pre class="term full">(.*?)</pre>', open(f).read(), re.S)
            if m:
                old_shots[name] = m.group(1)

    examples = []
    with tempfile.TemporaryDirectory(prefix='mcpdocs-') as tmp:
        env = dict(os.environ, GOFLAGS='-mod=mod')
        print('temporary module with %s@%s ...' % (SDK, SDK_VERSION))
        make_module(srcs, tmp, env)
        APIS = {pid: api(path, tmp) for pid, path in PKGS}
        API_NAMES = {pid: {it['name'] for it in items} for pid, items in APIS.items()}
        print('go vet + gofmt on %d examples...' % len(srcs))
        vet(tmp, env)
        if not args.no_shots:
            r = go('build', '-o', os.path.join(tmp, 'bin', 'harness'), './harness', cwd=tmp, env=env)
            if r.returncode != 0:
                sys.exit('harness build failed:\n' + r.stderr)
        for name, src in srcs.items():
            meta = parse_header(src)
            mod = next(m for pre, m in EX_MODULE if name.startswith(pre))
            if args.no_shots:
                shot = old_shots.get(name, '')
            else:
                print('  run', name)
                shot = ansi_to_html(transcript(tmp, name, env))
            examples.append(dict(name=name, src=src, mod=mod, uses=analyze(src, API_NAMES), shot=shot, **meta))

    examples.sort(key=lambda e: (ORDER.index(e['mod']), e['stars'], e['name']))
    USED_BY = {}
    for e in examples:
        for k in e['uses']:
            USED_BY.setdefault(k, []).append(e['name'])
    color_of = {m['id']: m['color'] for m in MODULES}
    color_of.update({k: v['color'] for k, v in EX_ONLY.items()})
    os.makedirs(os.path.join(SITE, 'examples'), exist_ok=True)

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

    def render_groups(pkgid, groups, pool):
        out = []
        for header_text, pred in groups:
            sel = [it for it in pool if id(it) not in taken and pred(it)]
            for it in sel:
                taken.add(id(it))
            if not sel:
                continue
            width = min(max(len(sig_prefix(pkgid, it) + it['name'] + it['rest']) for it in sel), 80)
            out.append('    <span class="c">// %s</span>' % html.escape(header_text))
            out.extend(render_line(pkgid, it, width) for it in sel)
            out.append('')
        return out

    taken = set()
    rendered = {}
    for m in MODULES:
        if m['pkg']:
            rendered[m['id']] = '\n'.join(render_groups('mcp', m['groups'], APIS['mcp'])).rstrip()
        else:
            out = []
            for pid, _ in EXTRA_PKGS:
                out += render_groups(pid, [('package %s' % pid, lambda i: True)], APIS[pid])
            rendered[m['id']] = '\n'.join(out).rstrip()

    total = sum(len(v) for v in APIS.values())
    distinct = sum(len(v) for v in API_NAMES.values())
    covered = sum(1 for pid, names in API_NAMES.items() for n in names if '%s.%s' % (pid, n) in USED_BY)
    cs = ['<div id="csheader">',
          '<p id="title">MCP Go SDK — servers and clients for the Model Context Protocol</p>',
          '<p id="plinks">[<a href="https://github.com/modelcontextprotocol/go-sdk">go-sdk</a>]'
          '[<a href="https://pkg.go.dev/github.com/modelcontextprotocol/go-sdk/mcp">pkg.go.dev</a>]'
          '[<a href="https://modelcontextprotocol.io/specification">spec</a>]'
          '[<a href="https://github.com/modelcontextprotocol/go-sdk/tree/main/examples">official examples</a>]</p>',
          '<p id="version">github.com/modelcontextprotocol/go-sdk %s quick reference card  '
          '[<a id="downpdf" href="javascript:window.print()">print / save as PDF</a>]</p>' % SDK_VERSION,
          '</div>',
          '<p class="hint">Function names <a class="fn used" href="examples.html">underlined like this</a> are used in at least one '
          'example: click to see which. %d of %d distinct names (%d signatures) are covered by the %d examples. '
          'JSON (un)marshalers and the <code>Get/SetProgressToken</code> methods that every <code>*Params</code> type has are left out.</p>'
          % (covered, distinct, total, len(examples)),
          '<p class="jump">' + ' '.join('<a class="chip %s" href="#p%s">%s</a>' % (m['color'], m['id'], m['title']) for m in MODULES)
          + ' <a class="chip structs" href="#pstructs">structs</a> <a class="chip colors" href="#pmethods">methods · schema tags</a></p>']
    for m in MODULES:
        cs.append('<p class="ptitle %s" id="p%s">%s <span class="sub">%s</span> <a href="#p%s">→</a></p>' % (
            m['color'], m['id'], m['title'], html.escape(m['sub']), m['id']))
        cs.append('<div class="module %s"><pre><code>%s</code></pre></div>' % (m['color'], rendered[m['id']]))
    cs.append('<div id="fullgroup"><div class="leftgroup"><p class="ptitle structs" id="pstructs">structs</p>'
              '<div class="module structs"><pre><code>%s</code></pre></div></div>' % hl(STRUCTS))
    cs.append('<div class="rightgroup"><p class="ptitle colors" id="pmethods">methods · schema tags</p>'
              '<div class="module colors"><pre><code>%s</code></pre></div></div></div>' % hl(METHODS))
    open(os.path.join(SITE, 'cheatsheet.html'), 'w').write(page('mcp docs - cheatsheet', '\n'.join(cs), 'cheatsheet', root=''))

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
<p>Examples are organized by colors depending on what they focus on. Every example is a complete <code>main.go</code>
that compiles against the SDK version above. The thumbnails are real output: <b>server</b> examples are started by a small
demo client that lists their features and calls them over stdio (the same way Claude Code does); the others run on their own.</p>
<p>Click on a category to filter examples:</p>
<div id="filter_menu"><div class="filter legendButton all active" data-filter="all">all</div>%s</div>
<p id="filter_function_label">Or filter by the functions used in the example:</p>
<div id="filter_function"><input type="text" placeholder="function name, e.g. mcp.AddTool or Elicit"><p id="matches_counter"></p></div>
<p>Examples are rated by complexity with stars: one star (⭐☆☆☆) for the basic ones and four stars (⭐⭐⭐⭐) for the most complex.</p>
<div id="container">%s</div>
</div>''' % (filters, '\n'.join(cards))
    open(os.path.join(SITE, 'examples.html'), 'w').write(page('mcp docs - examples', body, 'examples',
                                                              scripts='<script src="../common/examples.js"></script>'))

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
        run = ('mkdir {n} && cd {n}\ngo mod init {n}\n# save the code below as main.go, then:\n'
               'go get {sdk}@{v}\ngo mod tidy\n').format(n=e['name'], sdk=SDK, v=SDK_VERSION)
        run += e['keys'].split(':', 1)[1].strip() if e['keys'] else 'go run .'
        if e['name'] in DEMOS:
            run += '\n# or try it in a browser UI:\nnpx @modelcontextprotocol/inspector "$PWD/%s"' % e['keys'].split('-o ', 1)[1].split(' ', 1)[0]
        bar = 'demo client ⇄ %s  (stdio)' % e['name'] if e['name'] in DEMOS else 'go run .'
        n_lines = len(e['src'].rstrip('\n').split('\n'))
        nav = '<div class="exnav">%s<a href="../examples.html">all examples</a>%s</div>' % (
            '<a href="%s.html">← %s</a>' % (prev_e['name'], prev_e['name']) if prev_e else '<span></span>',
            '<a href="%s.html">%s →</a>' % (next_e['name'], next_e['name']) if next_e else '<span></span>')
        body = '''<div class="content example %s">
%s
<h1><span class="lib">%s</span> · %s <span class="difficulty">%s</span></h1>
<p class="exdesc">%s</p>
<div class="screen"><div class="screenbar"><i></i><i></i><i></i><span>%s</span></div><pre class="term full">%s</pre></div>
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
             html.escape(bar), e['shot'], ' '.join(chips), html.escape(run),
             '\n'.join(str(n) for n in range(1, n_lines + 1)), hl(e['src'].rstrip('\n')), nav,
             e['src'].replace('</script', '<\\/script'))
        script = '''<script>
const src = document.getElementById('rawsrc').textContent;
document.getElementById('dlbtn').href = URL.createObjectURL(new Blob([src], {type: 'text/plain'}));
document.getElementById('copybtn').onclick = function () {
  navigator.clipboard.writeText(src).then(() => { this.textContent = 'copied ✔'; setTimeout(() => this.textContent = 'copy code', 1500); });
};
</script>'''
        open(os.path.join(SITE, 'examples', e['name'] + '.html'), 'w').write(
            page('mcp docs - %s' % e['name'].replace('_', ' '), body, 'examples', root='../', scripts=script))
        keep.add(e['name'] + '.html')
    for f in os.listdir(os.path.join(SITE, 'examples')):
        if f.endswith('.html') and f not in keep:
            os.remove(os.path.join(SITE, 'examples', f))

    write_index(examples)

    unused = sorted('%s.%s' % (pid, n) for pid, names in API_NAMES.items() for n in names if '%s.%s' % (pid, n) not in USED_BY)
    print('examples: %d   covered names: %d/%d' % (len(examples), covered, distinct))
    print('not used by any example (%d):' % len(unused))
    print('  ' + ', '.join(unused))


ARCH_SVG = '''<svg viewBox="0 0 780 300" xmlns="http://www.w3.org/2000/svg" font-family="Courier New, monospace" font-size="15">
<defs><marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#505050"/></marker></defs>
<g stroke-width="5">
<rect x="20" y="20" width="190" height="260" fill="#e1e1e1" stroke="#898888"/>
<rect x="40" y="70" width="150" height="60" fill="#ffffff" stroke="#505050"/>
<rect x="40" y="190" width="150" height="60" fill="#ebddae" stroke="#d3b157"/>
<rect x="570" y="20" width="190" height="260" fill="#f0d6d6" stroke="#e66666"/>
<rect x="590" y="70" width="150" height="40" fill="#c8eabf" stroke="#75a06d"/>
<rect x="590" y="130" width="150" height="40" fill="#bedce8" stroke="#5d9cbd"/>
<rect x="590" y="190" width="150" height="40" fill="#e3d4f3" stroke="#a77de0"/>
</g>
<g fill="#303030" text-anchor="middle">
<text x="115" y="48" font-weight="bold">host</text>
<text x="115" y="97" font-weight="bold">LLM</text><text x="115" y="116" font-size="12">picks tools</text>
<text x="115" y="217" font-weight="bold">mcp.Client</text><text x="115" y="236" font-size="12">ClientSession</text>
<text x="665" y="48" font-weight="bold">mcp.Server</text>
<text x="665" y="95">tools</text><text x="665" y="155">resources</text><text x="665" y="215">prompts</text>
<text x="665" y="262" font-size="12">ServerSession</text>
</g>
<g stroke="#505050" stroke-width="2.5" fill="none" marker-end="url(#ar)">
<path d="M115,132 L115,186"/>
<path d="M214,205 L566,205"/>
<path d="M566,240 L214,240"/>
</g>
<g fill="#828282" font-size="12" text-anchor="middle">
<text x="135" y="165" text-anchor="start">calls</text>
<text x="390" y="196">tools/call · resources/read · prompts/get</text>
<text x="390" y="258">results · notifications · input requests</text>
<text x="390" y="140" font-size="13" fill="#5d9cbd">stdio | streamable HTTP</text>
</g>
</svg>'''


def write_index(examples):
    lib_cards = [
        ('core', 'Server', 'mcp.NewServer · mcp.AddTool',
         'Exposes tools (the model calls them), resources (data the app reads by URI) and prompts (templates the user picks). '
         'Handlers are plain Go functions; the SDK does the JSON-RPC.'),
        ('shapes', 'Client', 'mcp.NewClient · ClientSession',
         'Connects to a server, lists and calls its features, and answers what the server asks back (elicitation, logs, progress). '
         'Claude Code is an MCP client.'),
        ('textures', 'Transports', 'Stdio · Command · HTTP',
         'How the bytes travel: stdin/stdout for local servers, Streamable HTTP for remote ones, in-memory pipes for tests.'),
    ]
    tiles = [
        ('cheatsheet.html', 'cheatsheet', 'core'), ('examples.html', '%d examples' % len(examples), 'shapes'),
        ('https://pkg.go.dev/github.com/modelcontextprotocol/go-sdk/mcp', 'mcp on pkg.go.dev', 'textures'),
        ('https://github.com/modelcontextprotocol/go-sdk', 'go-sdk on github', 'text'),
        ('https://modelcontextprotocol.io/specification', 'MCP specification', 'models'),
        ('https://github.com/modelcontextprotocol/go-sdk/tree/main/examples', 'official examples', 'audio'),
        ('https://modelcontextprotocol.io/docs/tools/inspector', 'MCP Inspector', 'shaders'),
        ('https://docs.anthropic.com/en/docs/claude-code/mcp', 'MCP in Claude Code', 'apps'),
    ]
    snippet = hl('''type In struct {
    Name string `json:"name" jsonschema:"who to greet"`
}

func greet(ctx context.Context, req *mcp.CallToolRequest, in In) (*mcp.CallToolResult, any, error) {
    return &mcp.CallToolResult{
        Content: []mcp.Content{&mcp.TextContent{Text: "Hi " + in.Name}},
    }, nil, nil
}

func main() {
    s := mcp.NewServer(&mcp.Implementation{Name: "hello", Version: "v1.0.0"}, nil)
    mcp.AddTool(s, &mcp.Tool{Name: "greet", Description: "say hi"}, greet)
    if err := s.Run(context.Background(), &mcp.StdioTransport{}); err != nil {
        log.Fatal(err)                   // stderr only: stdout is the protocol
    }
}''')
    body = '''<div class="content">
<p class="tagline">A quick reference for building <b>Model Context Protocol</b> servers and clients in Go with the official
<b>go-sdk</b> (<code>github.com/modelcontextprotocol/go-sdk/mcp</code>).</p>
<div class="libs">%s</div>
<h2>the picture</h2>
<p>An MCP <b>host</b> (Claude Code, Claude Desktop, an IDE) runs one <b>client</b> per server. The client starts your server
(or connects to its URL), asks what it offers, and the model decides when to call a tool. Everything is JSON-RPC: requests
both ways, plus notifications. Your server never talks to the model directly.</p>
<div class="diagram">%s</div>
<pre class="snippet"><code>%s</code></pre>
<p>Build it and register it with Claude Code: <code>go build -o hello . &amp;&amp; claude mcp add hello -- "$PWD/hello"</code>.
To poke at it by hand, use the MCP Inspector: <code>npx @modelcontextprotocol/inspector "$PWD/hello"</code>.</p>
<h2>learning resources</h2>
<div class="tiles">%s</div>
<h2>how this site is organized</h2>
<ul>
<li><b>cheatsheet</b>: every exported function and method of the SDK, grouped by topic, one line each with a short
description (extracted with <code>go doc</code> from %s), plus the structs you fill in most and a map from
protocol methods to Go calls.</li>
<li><b>examples</b>: small, complete programs: one feature per server example (typed tools, errors, resources, templates,
prompts, progress, elicitation, completion, middleware, subscriptions…), clients, transports and a complete notes server.
The output shown is real: each server is driven by a demo client over stdio.</li>
<li>Names in the cheatsheet that appear in an example link to the examples that use them, and each example links
back to the cheatsheet entries it uses.</li>
<li>The SDK speaks protocol version <b>2026-07-28</b> by default and falls back to older versions for older peers.
The big change for server authors: a tool that needs the user (elicitation), the client's model (sampling) or the client's
folders (roots) no longer sends a request in the middle of the call. It returns <code>InputRequests</code>, and the client
answers and calls the tool again. The elicitation, sampling and roots examples handle both ways.</li>
<li>Roots, sampling and logging are <b>deprecated</b> in protocol version 2026-07-28 (SEP-2577). They still work and many
clients use them, so they have examples, marked as deprecated.</li>
<li>Regenerate everything with <code>python3 docs/_tools/build_mcp.py</code>. The SDK is fetched into a temporary module,
so this repo's <code>go.mod</code> is not touched.</li>
</ul>
<h2>versions</h2>
<ul><li>%s %s</li></ul>
</div>''' % (
        ''.join('<div class="lib-card %s"><h3>%s</h3><p>%s</p><code>%s</code></div>' % (c, t, html.escape(d), p) for c, t, p, d in lib_cards),
        ARCH_SVG, snippet,
        ''.join('<a class="tile %s" href="%s"%s>%s</a>' % (c, h, ' target="_blank"' if h.startswith('http') else '', t) for h, t, c in tiles),
        SDK_VERSION, SDK, SDK_VERSION)
    open(os.path.join(SITE, 'index.html'), 'w').write(page('mcp docs - MCP Go SDK', body, 'about'))


if __name__ == '__main__':
    main()
