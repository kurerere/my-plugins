import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / "skills/stitch-sync"
SCRIPTS_DIR = SKILL_DIR / "scripts"


class StitchSyncTests(unittest.TestCase):
    def setUp(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def run_node(self, args, cwd=None, check=True):
        return subprocess.run(
            ["node", *args],
            cwd=cwd or self.work,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=check,
        )

    def test_all_mjs_syntax_and_snapshot_help(self):
        mjs_files = sorted(SCRIPTS_DIR.rglob("*.mjs"))
        self.assertGreaterEqual(len(mjs_files), 7)
        for f in mjs_files:
            res = self.run_node(["--check", str(f)], check=False)
            self.assertEqual(res.returncode, 0, f"syntax error in {f}: {res.stderr}")

        help_res = self.run_node([str(SCRIPTS_DIR / "snapshot.ts"), "--help"], check=False)
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("--api-prefixes", help_res.stdout)
        self.assertIn("--storage", help_res.stdout)

    def test_config_and_html_diff_unit(self):
        test_file = self.work / "unit.test.mjs"
        test_file.write_text(
            f"""
import assert from 'node:assert/strict'
import {{ pathToFileURL }} from 'node:url'
import path from 'node:path'

const skillDir = {json.dumps(str(SKILL_DIR))}
const cfg = await import(pathToFileURL(path.join(skillDir, 'scripts/lib/config.mjs')).href)
const diff = await import(pathToFileURL(path.join(skillDir, 'scripts/lib/html-diff.mjs')).href)

// urlOf: history vs hash vs explicit url
const baseCfg = {{ devServer: 'http://127.0.0.1:5173', routeMode: 'history', deviceType: 'DESKTOP', canvas: cfg.DEFAULTS.canvas }}
assert.equal(cfg.urlOf({{ slug: 'home', route: '' }}, baseCfg), 'http://127.0.0.1:5173/')
assert.equal(cfg.urlOf({{ slug: 'dash', route: '/dashboard' }}, baseCfg), 'http://127.0.0.1:5173/dashboard')
assert.equal(cfg.urlOf({{ slug: 'dash', route: 'dashboard', routeMode: 'hash' }}, baseCfg), 'http://127.0.0.1:5173/#/dashboard')
assert.equal(cfg.urlOf({{ slug: 'ext', url: 'https://a.test/x' }}, baseCfg), 'https://a.test/x')

// widthOf & deviceTypeOf
assert.equal(cfg.widthOf({{ slug: 'p', category: 'page' }}, baseCfg), 1440)
assert.equal(cfg.deviceTypeOf({{ slug: 'p', category: 'page' }}, baseCfg), 'DESKTOP')
assert.equal(cfg.widthOf({{ slug: 'm', category: 'page', viewport: '390x844' }}, baseCfg), 390)
assert.equal(cfg.deviceTypeOf({{ slug: 'm', category: 'page', viewport: '390x844' }}, baseCfg), 'MOBILE')
assert.equal(cfg.widthOf({{ slug: 't', category: 'page', viewport: '768x1024' }}, baseCfg), 768)
assert.equal(cfg.deviceTypeOf({{ slug: 't', category: 'page', viewport: '768x1024' }}, baseCfg), 'TABLET')

// indexMetadata covers both screens and overlays
const idx = cfg.indexMetadata({{
  screens: [{{ slug: 'home', canvasNodeId: 'n1', sourceUri: 'screens/home/index.html' }}],
  overlays: [{{ slug: 'dlg', canvasNodeId: 'n2', sourceUri: 'screens/dlg/index.html' }}],
}})
assert.equal(idx.bySlug.get('dlg').canvasNodeId, 'n2')
assert.equal(idx.byNodeId.get('n1').slug, 'home')

// normalizeHtmlForHash strips @font-face & whitespace
const h1 = cfg.normalizeHtmlForHash('<style>@font-face {{ src: url(x); }}</style>  <div>Hi</div>')
const h2 = cfg.normalizeHtmlForHash('<div>Hi</div>')
assert.equal(h1.sha256, h2.sha256)

// html-diff: data-URI fingerprint + token/text/structure deltas
const baseHtml = `<!doctype html><html><head><title>Old</title><style>:root {{ --brand: #111111; }} @font-face {{ src: url(a); }} .btn {{ border-radius: 4px; }}</style></head><body><main><h1>Dashboard</h1><button class="btn">Save</button><img src="data:image/png;base64,AAAA"/></main></body></html>`
const remoteHtml = `<!doctype html><html><head><title>New</title><style>:root {{ --brand: #2563eb; }} .btn {{ border-radius: 8px; }}</style></head><body><main><h1>Overview</h1><button class="btn primary">Publish</button><img src="data:image/png;base64,BBBB"/></main></body></html>`
const res = diff.diffSnapshots(baseHtml, remoteHtml, {{ slug: 'home', localComponent: 'src/Home.tsx' }})
assert.equal(res.changed, true)
assert.equal(res.tokens.cssVars.changed['--brand'].to, '#2563eb')
assert.ok(res.texts.added.includes('Publish'))
assert.ok(res.texts.removed.includes('Save'))
assert.ok(res.assets.added.some((a) => a.startsWith('data-fingerprint:image/png:')))
assert.ok(!res.markdown.includes('AAAA') && !res.markdown.includes('BBBB'))
assert.ok(res.markdown.includes('src/Home.tsx'))

const bp = diff.describeNewScreen(remoteHtml, {{ slug: 'new-page' }})
assert.ok(bp.markdown.includes('Overview'))

assert.doesNotThrow(() => cfg.assertNodeVersion(22, 6, '22.6.0'))
assert.doesNotThrow(() => cfg.assertNodeVersion(22, 6, '24.0.0'))
assert.throws(
  () => cfg.assertNodeVersion(22, 6, '22.5.0'),
  (e) => e.code === 'UNSUPPORTED_NODE' && e.message.includes('22.6'),
)
assert.throws(
  () => cfg.assertNodeVersion(22, 6, '20.18.0'),
  (e) => e.code === 'UNSUPPORTED_NODE' && e.message.includes('22.6'),
)
console.log('UNIT_OK')
""",
            encoding="utf-8",
        )
        res = self.run_node([str(test_file)], check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("UNIT_OK", res.stdout)

    def test_init_publish_pull_comments_and_tokens_flow(self):
        proj = self.work / "mock-app"
        (proj / "src").mkdir(parents=True)
        (proj / "node_modules/puppeteer").mkdir(parents=True)
        (proj / "node_modules/puppeteer/package.json").write_text('{"name":"puppeteer"}', encoding="utf-8")
        (proj / "package.json").write_text(
            json.dumps({"name": "mock-app", "dependencies": {"vite": "^5.0.0", "react": "^18.0.0"}}),
            encoding="utf-8",
        )
        (proj / "src/index.css").write_text(
            ":root {\n  --primary: #111111;\n  --bg: #ffffff;\n  --only-code: #999999;\n}\n",
            encoding="utf-8",
        )
        (proj / "DESIGN.md").write_text(
            "# Design\n\n- `--primary`: `#2563eb`\n- `--bg`: `#ffffff`\n- `--only-design`: `#f59e0b`\n",
            encoding="utf-8",
        )

        # 1. init.mjs
        init_res = self.run_node(
            [str(SCRIPTS_DIR / "init.mjs"), "--project-id", "123456"],
            cwd=proj,
            check=False,
        )
        self.assertEqual(init_res.returncode, 0, init_res.stderr)
        cfg = json.loads((proj / ".stitch/config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["routeMode"], "history")
        self.assertEqual(cfg["deviceType"], "DESKTOP")
        self.assertEqual(cfg["devServer"], "http://127.0.0.1:5173")
        self.assertIn("src/index.css", cfg["designTokens"])
        gitignore = (proj / ".gitignore").read_text(encoding="utf-8")
        self.assertIn(".stitch/cache/", gitignore)

        # 2. tokens.mjs audit
        tok_res = self.run_node([str(SCRIPTS_DIR / "tokens.mjs"), "audit", "--json"], cwd=proj, check=False)
        self.assertEqual(tok_res.returncode, 0, tok_res.stderr)
        tok_data = json.loads(tok_res.stdout)
        self.assertEqual(tok_data["cssVars"]["matched"], ["--bg"])
        self.assertEqual(tok_data["cssVars"]["mismatched"][0]["name"], "--primary")
        self.assertIn("--only-design", tok_data["cssVars"]["onlyInDesignMd"])
        self.assertIn("--only-code", tok_data["cssVars"]["onlyInCode"])

        # 3. Prepare surfaces & snapshots
        surfaces = [
            {
                "slug": "dashboard",
                "title": "工作台",
                "category": "page",
                "route": "dashboard",
                "localComponent": "src/pages/Dashboard.tsx",
            },
            {
                "slug": "dlg-edit",
                "title": "编辑弹窗",
                "category": "dialog",
                "route": "dashboard",
                "localComponent": "src/components/EditDialog.tsx",
            },
        ]
        (proj / ".stitch/surfaces.json").write_text(json.dumps(surfaces, indent=2), encoding="utf-8")
        dash_html = "<!doctype html><html><head><title>Dash</title></head><body><h1>Dash v1</h1></body></html>"
        dlg_html = "<!doctype html><html><head><title>Dlg</title></head><body><div role='dialog'>Edit</div></body></html>"
        (proj / ".stitch/designs/dashboard.html").write_text(dash_html, encoding="utf-8")
        (proj / ".stitch/designs/dlg-edit.html").write_text(dlg_html, encoding="utf-8")

        # 4. publish.mjs --plan --design --no-measure
        plan_res = self.run_node(
            [str(SCRIPTS_DIR / "publish.mjs"), "--plan", "--design", "--no-measure"],
            cwd=proj,
            check=False,
        )
        self.assertEqual(plan_res.returncode, 0, plan_res.stderr)
        plan = json.loads((proj / ".stitch/cache/push-plan.json").read_text(encoding="utf-8"))
        self.assertEqual(len(plan["fileSaveBatches"]), 1)
        self.assertEqual(len(plan["canvasAdd"]), 2)
        self.assertEqual(plan["canvasAdd"][0]["args"]["deviceType"], "DESKTOP")
        self.assertEqual(plan["canvasAdd"][0]["args"]["width"], 1440)
        self.assertEqual(plan["canvasAdd"][0]["args"]["requestId"], "stitch-sync-123456-dashboard")
        self.assertEqual(plan["designSystem"]["canvasAdd"]["sourceType"], "DESIGN_SYSTEM")

        # 5. publish.mjs --record
        record_file = proj / ".stitch/cache/push-result.json"
        record_file.write_text(
            json.dumps(
                {
                    "savedFiles": [
                        {"path": "screens/dashboard/index.html", "etag": "etag_dash_1", "contentSizeBytes": len(dash_html)},
                        {"path": "screens/dlg-edit/index.html", "etag": "etag_dlg_1", "contentSizeBytes": len(dlg_html)},
                        {"path": "DESIGN.md", "etag": "etag_ds_1", "contentSizeBytes": 60},
                    ],
                    "addedNodes": [
                        {"sourceUri": "screens/dashboard/index.html", "name": "projects/123456/canvasNodes/node_dash", "x": 0, "y": 400, "width": 1440, "height": 900},
                        {"sourceUri": "screens/dlg-edit/index.html", "name": "projects/123456/canvasNodes/node_dlg", "x": 0, "y": 1460, "width": 1440, "height": 900},
                        {"sourceUri": "DESIGN.md", "name": "projects/123456/canvasNodes/node_ds"},
                    ],
                }
            ),
            encoding="utf-8",
        )
        rec_res = self.run_node(
            [str(SCRIPTS_DIR / "publish.mjs"), "--record", str(record_file)],
            cwd=proj,
            check=False,
        )
        self.assertEqual(rec_res.returncode, 0, rec_res.stderr)
        meta = json.loads((proj / ".stitch/metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["screens"][0]["canvasNodeId"], "node_dash")
        self.assertEqual(meta["overlays"][0]["canvasNodeId"], "node_dlg")
        self.assertEqual(meta["designSystem"]["canvasNodeId"], "node_ds")
        self.assertTrue((proj / ".stitch/cache/baselines/dashboard.html").exists())

        # 6. Conflict protection on publish when remote etag moved
        remote_list = proj / ".stitch/cache/remote-list.json"
        remote_list.write_text(
            json.dumps(
                {
                    "entries": [
                        {"path": "screens/dashboard/index.html", "etag": "etag_dash_2"},
                        {"path": "screens/dlg-edit/index.html", "etag": "etag_dlg_1"},
                        {"path": "DESIGN.md", "etag": "etag_ds_1"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        conflict_res = self.run_node(
            [str(SCRIPTS_DIR / "publish.mjs"), "--plan", "--no-measure", "--remote-files", str(remote_list)],
            cwd=proj,
            check=False,
        )
        self.assertEqual(conflict_res.returncode, 2)
        conflict_plan = json.loads((proj / ".stitch/cache/push-plan.json").read_text(encoding="utf-8"))
        self.assertEqual(conflict_plan["conflicts"][0]["slug"], "dashboard")

        # 7. sync-pull.mjs status (test in-sync, local-ahead, remote-ahead, conflict, remote-new, local-new)
        # Modify dlg-edit locally -> local-ahead; dashboard -> conflict (modify local + remote_list already has etag_dash_2)
        (proj / ".stitch/designs/dashboard.html").write_text(dash_html.replace("Dash v1", "Dash local"), encoding="utf-8")
        (proj / ".stitch/designs/dlg-edit.html").write_text(dlg_html.replace("Edit", "Edit local"), encoding="utf-8")
        surfaces.append({"slug": "only-local", "title": "Local", "category": "page", "route": "local"})
        (proj / ".stitch/surfaces.json").write_text(json.dumps(surfaces, indent=2), encoding="utf-8")
        (proj / ".stitch/designs/only-local.html").write_text("<html><body>OnlyLocal</body></html>", encoding="utf-8")
        remote_list.write_text(
            json.dumps(
                {
                    "entries": [
                        {"path": "screens/dashboard/index.html", "etag": "etag_dash_2"},
                        {"path": "screens/dlg-edit/index.html", "etag": "etag_dlg_1"},
                        {"path": "screens/only-remote/index.html", "etag": "etag_rem_1"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        st_res = self.run_node(
            [str(SCRIPTS_DIR / "sync-pull.mjs"), "status", "--remote-files", str(remote_list), "--json"],
            cwd=proj,
            check=False,
        )
        self.assertEqual(st_res.returncode, 0, st_res.stderr)
        st_data = json.loads(st_res.stdout)
        by_slug = {x["slug"]: x["state"] for x in st_data["items"]}
        self.assertEqual(by_slug["dashboard"], "conflict")
        self.assertEqual(by_slug["dlg-edit"], "local-ahead")
        self.assertEqual(by_slug["only-local"], "local-new")
        self.assertEqual(by_slug["only-remote"], "remote-new")

        # 8. sync-pull.mjs diff
        remote_contents = proj / ".stitch/cache/remote-contents.json"
        remote_dash_html = "<!doctype html><html><head><title>Dash</title></head><body><h1>Dash Stitch</h1><button>Export</button></body></html>"
        remote_contents.write_text(
            json.dumps(
                {
                    "fileEntries": [
                        {"path": "screens/dashboard/index.html", "etag": "etag_dash_2", "content": remote_dash_html},
                        {"path": "screens/only-remote/index.html", "etag": "etag_rem_1", "content": "<html><body><h2>New Screen</h2></body></html>"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        diff_res = self.run_node(
            [str(SCRIPTS_DIR / "sync-pull.mjs"), "diff", "--remote-files", str(remote_contents), "--json"],
            cwd=proj,
            check=False,
        )
        self.assertEqual(diff_res.returncode, 0, diff_res.stderr)
        diff_data = json.loads(diff_res.stdout)
        self.assertEqual(diff_data["count"], 2)
        dash_md = (proj / ".stitch/cache/diff-dashboard.md").read_text(encoding="utf-8")
        self.assertIn("src/pages/Dashboard.tsx", dash_md)
        self.assertIn("Export", dash_md)

        # 9. sync-pull.mjs comments
        remote_comments = proj / ".stitch/cache/remote-comments.json"
        remote_comments.write_text(
            json.dumps(
                {
                    "commentThreads": [
                        {
                            "threadId": "th_1",
                            "anchorId": "node_dlg",
                            "state": "ACTIVE",
                            "rootComment": {"author": {"displayName": "Alice"}, "text": "按钮间距再大一点"},
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        cmt_res = self.run_node(
            [str(SCRIPTS_DIR / "sync-pull.mjs"), "comments", "--remote-comments", str(remote_comments), "--json"],
            cwd=proj,
            check=False,
        )
        self.assertEqual(cmt_res.returncode, 0, cmt_res.stderr)
        cmt_data = json.loads(cmt_res.stdout)
        self.assertEqual(cmt_data["threads"][0]["slug"], "dlg-edit")
        self.assertEqual(cmt_data["threads"][0]["localComponent"], "src/components/EditDialog.tsx")

        # 10. sync-pull.mjs ack
        ack_res = self.run_node(
            [str(SCRIPTS_DIR / "sync-pull.mjs"), "ack", "dashboard", "--from-remote-files", str(remote_contents)],
            cwd=proj,
            check=False,
        )
        self.assertEqual(ack_res.returncode, 0, ack_res.stderr)
        meta_after = json.loads((proj / ".stitch/metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta_after["screens"][0]["file"]["etag"], "etag_dash_2")

    def test_dev_proxy_bearer_and_storage_injection(self):
        test_file = self.work / "proxy.test.mjs"
        test_file.write_text(
            f"""
import assert from 'node:assert/strict'
import {{ spawn }} from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import net from 'node:net'
import path from 'node:path'

const freePort = () => new Promise((resolve, reject) => {{
  const s = net.createServer()
  s.listen(0, '127.0.0.1', () => {{
    const port = s.address().port
    s.close(() => resolve(port))
  }})
  s.on('error', reject)
}})

const upstreamPort = await freePort()
const proxyPort = await freePort()
let seenAuth = ''
let seenNonApiAuth = ''

const upstream = http.createServer((req, res) => {{
  if (req.url === '/login' && req.method === 'POST') {{
    res.writeHead(200, {{ 'Content-Type': 'application/json' }})
    res.end(JSON.stringify({{ data: {{ jwt: 'tok_xyz' }} }}))
    return
  }}
  if (req.url === '/v2/items') {{
    seenAuth = req.headers.authorization || ''
    res.writeHead(200, {{ 'Content-Type': 'application/json' }})
    res.end('[]')
    return
  }}
  seenNonApiAuth = req.headers.authorization || ''
  res.writeHead(200, {{ 'Content-Type': 'text/html' }})
  res.end('<!doctype html><html><head><title>App</title></head><body>Hi</body></html>')
}})
await new Promise((r) => upstream.listen(upstreamPort, '127.0.0.1', r))

const proj = path.join({json.dumps(str(self.work))}, 'proxy-proj')
fs.mkdirSync(path.join(proj, '.stitch'), {{ recursive: true }})
fs.writeFileSync(path.join(proj, '.stitch/config.json'), JSON.stringify({{
  projectId: 'p1',
  depsRoot: '.',
  devServer: `http://127.0.0.1:${{upstreamPort}}`,
  apiPrefixes: ['/v2'],
  proxy: {{ authPort: proxyPort, anonPort: proxyPort + 1 }},
  auth: {{
    mode: 'bearer',
    url: `http://127.0.0.1:${{upstreamPort}}/login`,
    usernameField: 'user',
    passwordField: 'pass',
    usernameEnv: 'TEST_USER',
    passwordEnv: 'TEST_PASS',
    tokenPath: 'data.jwt',
    storageKey: 'my_jwt',
  }}
}}))

const proxyScript = path.join({json.dumps(str(SCRIPTS_DIR))}, 'dev-proxy.mjs')
const child = spawn('node', [proxyScript], {{
  cwd: proj,
  env: {{ ...process.env, TEST_USER: 'u', TEST_PASS: 'p' }},
  stdio: ['ignore', 'pipe', 'pipe'],
}})

await new Promise((resolve, reject) => {{
  const timer = setTimeout(() => reject(new Error('proxy start timeout')), 5000)
  child.stdout.on('data', (d) => {{
    if (d.toString().includes(`proxy on ${{proxyPort}}`)) {{
      clearTimeout(timer)
      resolve()
    }}
  }})
  child.stderr.on('data', (d) => {{
    // keep reading
  }})
}})

try {{
  const htmlRes = await fetch(`http://127.0.0.1:${{proxyPort}}/`)
  const html = await htmlRes.text()
  assert.ok(html.includes('localStorage.setItem("my_jwt","tok_xyz")'))
  assert.equal(seenNonApiAuth, '')

  const apiRes = await fetch(`http://127.0.0.1:${{proxyPort}}/v2/items`)
  assert.equal(apiRes.status, 200)
  assert.equal(seenAuth, 'Bearer tok_xyz')
  console.log('PROXY_OK')
}} finally {{
  child.kill()
  upstream.close()
}}
""",
            encoding="utf-8",
        )
        res = self.run_node([str(test_file)], check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("PROXY_OK", res.stdout)

    def test_mcp_client_json_with_data_uri_and_strong_etag_publish(self):
        proj = self.work / "mcp-app"
        (proj / ".stitch/designs").mkdir(parents=True)
        (proj / "DESIGN.md").write_text("# Design\n\n- `--primary`: `#2563eb`\n", encoding="utf-8")
        (proj / ".stitch/config.json").write_text(
            json.dumps(
                {
                    "projectId": "123456",
                    "depsRoot": ".",
                    "devServer": "http://127.0.0.1:5173",
                    "designFile": "DESIGN.md",
                }
            ),
            encoding="utf-8",
        )
        (proj / ".stitch/surfaces.json").write_text(
            json.dumps(
                [
                    {
                        "slug": "dashboard",
                        "title": "工作台",
                        "category": "page",
                        "route": "dashboard",
                    }
                ]
            ),
            encoding="utf-8",
        )
        dash_html = "<!doctype html><html><head><title>Dash</title></head><body><h1>Dash v2</h1></body></html>"
        (proj / ".stitch/designs/dashboard.html").write_text(dash_html, encoding="utf-8")
        (proj / ".stitch/metadata.json").write_text(
            json.dumps(
                {
                    "projectId": "123456",
                    "designSystem": {
                        "sourceFile": "DESIGN.md",
                        "sourceUri": "DESIGN.md",
                        "etag": "etag_ds_1",
                        "canvasNodeId": "node_ds",
                    },
                    "screens": [
                        {
                            "slug": "dashboard",
                            "sourceUri": "screens/dashboard/index.html",
                            "canvasNodeId": "node_dash",
                            "canvas": {"x": 0, "y": 400, "width": 1440, "height": 900},
                            "file": {"etag": "etag_dash_1", "bytes": 80},
                        }
                    ],
                    "overlays": [],
                }
            ),
            encoding="utf-8",
        )

        # 1. Plan mode emits quoted Strong ETags
        plan_res = self.run_node(
            [str(SCRIPTS_DIR / "publish.mjs"), "--plan", "--design", "--no-measure"],
            cwd=proj,
            check=False,
        )
        self.assertEqual(plan_res.returncode, 0, plan_res.stderr + plan_res.stdout)
        plan = json.loads((proj / ".stitch/cache/push-plan.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["fileSaveBatches"][0][0]["etag"], '"etag_dash_1"')
        self.assertEqual(plan["designSystem"]["fileSave"]["files"][0]["etag"], '"etag_ds_1"')

        # 2. Direct MCP mode + parseJsonRpcResponse unit check against JSON with data: URI
        driver = self.work / "mcp_driver.mjs"
        driver.write_text(
            f"""
import assert from 'node:assert/strict'
import {{ spawn }} from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import {{ pathToFileURL }} from 'node:url'

const mcpMod = await import(pathToFileURL(path.join({json.dumps(str(SCRIPTS_DIR))}, 'lib/mcp-client.mjs')).href)

// Unit checks for parseJsonRpcResponse
const iconJson = JSON.stringify({{
  jsonrpc: '2.0',
  id: 2,
  result: {{ tools: [{{ name: 'stitch__file_save', icons: [{{ src: 'data:image/png;base64,iVBORw0' }}] }}] }},
}})
assert.equal(mcpMod.parseJsonRpcResponse(iconJson, 2, 'application/json; charset=utf-8').result.tools[0].name, 'stitch__file_save')
assert.equal(mcpMod.parseJsonRpcResponse(iconJson, 2, '').result.tools[0].name, 'stitch__file_save')

const ssePayload = [
  'event: message',
  'data: {{"jsonrpc":"2.0","id":1,',
  'data: "result":{{"ok":false}}}}',
  '',
  'data: {{"jsonrpc":"2.0","id":2,"result":{{"ok":true}}}}',
  '',
].join('\\n')
assert.equal(mcpMod.parseJsonRpcResponse(ssePayload, 2, 'text/event-stream').result.ok, true)

const seenSaveEtags = []
let currentDashEtag = '"etag_dash_1"'
let currentDsEtag = '"etag_ds_1"'
const server = http.createServer((req, res) => {{
  let raw = ''
  req.on('data', (c) => {{ raw += c }})
  req.on('end', () => {{
    const msg = JSON.parse(raw || '{{}}')
    const respondJson = (result) => {{
      res.writeHead(200, {{
        'Content-Type': 'application/json',
        'Mcp-Session-Id': 'sess-1',
      }})
      res.end(JSON.stringify({{ jsonrpc: '2.0', id: msg.id, result }}))
    }}
    if (msg.method === 'initialize') return respondJson({{ protocolVersion: '2025-06-18', capabilities: {{}} }})
    if (msg.method === 'notifications/initialized') {{
      res.writeHead(204)
      res.end()
      return
    }}
    if (msg.method === 'tools/list') {{
      return respondJson({{
        tools: [
          {{ name: 'stitch__file_list', icons: [{{ src: 'data:image/png;base64,AAAA' }}] }},
          {{ name: 'stitch__canvas_list' }},
          {{ name: 'stitch__file_save' }},
        ],
      }})
    }}
    if (msg.method === 'tools/call') {{
      const name = msg.params?.name
      const args = msg.params?.arguments || {{}}
      if (name === 'stitch__canvas_list') {{
        return respondJson({{
          content: [{{ type: 'text', text: JSON.stringify({{ canvasNodes: [
            {{ name: 'projects/123456/canvasNodes/node_dash', sourceType: 'SCREEN', sourceUri: 'screens/dashboard/index.html' }},
            {{ name: 'projects/123456/canvasNodes/node_ds', sourceType: 'DESIGN_SYSTEM', sourceUri: 'DESIGN.md' }},
          ] }}) }}],
        }})
      }}
      if (name === 'stitch__file_list') {{
        return respondJson({{
          content: [{{ type: 'text', text: JSON.stringify({{ fileEntries: [
            {{ path: 'screens/dashboard', mimeType: 'inode/directory', isDirectory: true }},
            {{ path: 'screens/dashboard/index.html', etag: currentDashEtag }},
            {{ path: 'DESIGN.md', etag: currentDsEtag }},
          ] }}) }}],
        }})
      }}
      if (name === 'stitch__file_save') {{
        const f = args.files?.[0] || {{}}
        seenSaveEtags.push({{ path: f.path, etag: f.etag }})
        const expected = f.path === 'DESIGN.md' ? '"etag_ds_1"' : '"etag_dash_1"'
        if (f.etag !== expected) {{
          return respondJson({{
            isError: true,
            content: [{{ type: 'text', text: `Etag mismatch: got ${{f.etag}} want ${{expected}}` }}],
          }})
        }}
        const nextEtag = f.path === 'DESIGN.md' ? '"etag_ds_2"' : '"etag_dash_2"'
        if (f.path === 'DESIGN.md') currentDsEtag = nextEtag
        else currentDashEtag = nextEtag
        return respondJson({{
          content: [{{ type: 'text', text: JSON.stringify({{ fileEntries: [
            {{ path: f.path, etag: nextEtag, contentSizeBytes: Buffer.byteLength(f.content || '', 'utf8') }},
          ] }}) }}],
        }})
      }}
    }}
    res.writeHead(404)
    res.end()
  }})
}})

await new Promise((r) => server.listen(0, '127.0.0.1', r))
const port = server.address().port
try {{
  const exitCode = await new Promise((resolve) => {{
    const child = spawn('node', [path.join({json.dumps(str(SCRIPTS_DIR))}, 'publish.mjs'), '--design', '--no-measure'], {{
      cwd: {json.dumps(str(proj))},
      env: {{ ...process.env, STITCH_MCP_URL: `http://127.0.0.1:${{port}}/mcp` }},
      stdio: ['ignore', 'pipe', 'pipe'],
    }})
    let out = ''
    child.stdout.on('data', (d) => {{ out += d }})
    child.stderr.on('data', (d) => {{ out += d }})
    child.on('exit', (code) => {{
      if (code !== 0) console.error(out)
      resolve(code)
    }})
  }})
  assert.equal(exitCode, 0)
  assert.deepEqual(seenSaveEtags, [
    {{ path: 'screens/dashboard/index.html', etag: '"etag_dash_1"' }},
    {{ path: 'DESIGN.md', etag: '"etag_ds_1"' }},
  ])
  const meta = JSON.parse(fs.readFileSync(path.join({json.dumps(str(proj))}, '.stitch/metadata.json'), 'utf8'))
  assert.equal(meta.screens[0].file.etag, 'etag_dash_2')
  assert.equal(meta.designSystem.etag, 'etag_ds_2')

  const statusResult = await new Promise((resolve) => {{
    const child = spawn('node', [path.join({json.dumps(str(SCRIPTS_DIR))}, 'sync-pull.mjs'), 'status', '--json'], {{
      cwd: {json.dumps(str(proj))},
      env: {{ ...process.env, STITCH_MCP_URL: `http://127.0.0.1:${{port}}/mcp` }},
      stdio: ['ignore', 'pipe', 'pipe'],
    }})
    let stdout = ''
    let stderr = ''
    child.stdout.on('data', (d) => {{ stdout += d }})
    child.stderr.on('data', (d) => {{ stderr += d }})
    child.on('exit', (code) => resolve({{ code, stdout, stderr }}))
  }})
  assert.equal(statusResult.code, 0, statusResult.stderr)
  const st = JSON.parse(statusResult.stdout)
  assert.equal(st.items.find((x) => x.slug === 'dashboard')?.state, 'in-sync')
  assert.equal(st.designSystem?.state, 'in-sync')
  assert.equal(st.items.some((x) => x.sourceUri === 'screens/dashboard'), false)
  console.log('MCP_STRONG_ETAG_OK')
}} finally {{
  server.close()
}}
""",
            encoding="utf-8",
        )
        res = self.run_node([str(driver)], check=False)
        self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
        self.assertIn("MCP_STRONG_ETAG_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
