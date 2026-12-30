// 批量抓取界面快照：按 surfaces.json 逐条调用 snapshot.ts。
// 用法（在项目根或任意子目录执行）：
//   node <skill-dir>/scripts/capture.mjs [slug...] [--force] [--out 目录] [--verbose] [--json]
// 输出默认 .stitch/designs/<slug>.html，路径由 .stitch/config.json 决定。
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { assertNodeVersion, loadConfig, loadDotEnv, normalizeHtmlForHash, urlOf, viewportOf } from './lib/config.mjs'

assertNodeVersion()

const here = path.dirname(fileURLToPath(import.meta.url))
const { root, config, surfacesFile, snapshotsDir, depsRoot } = loadConfig()
const args = process.argv.slice(2)
const force = args.includes('--force')
const verbose = args.includes('--verbose')
const jsonOut = args.includes('--json')
const outIdx = args.indexOf('--out')
const outDir = outIdx >= 0 ? path.resolve(args[outIdx + 1]) : snapshotsDir
const only = args.filter((a, i) => !a.startsWith('--') && (outIdx < 0 || i !== outIdx + 1))

if (!fs.existsSync(surfacesFile)) {
    console.error(`缺少 surface 清单：${surfacesFile}`)
    console.error('可从技能 assets/surfaces.example.json 复制后按项目补充。')
    process.exit(1)
}
const surfaces = JSON.parse(fs.readFileSync(surfacesFile, 'utf8')).filter(
    (s) => !only.length || only.includes(s.slug),
)
fs.mkdirSync(outDir, { recursive: true })

function resolveDirectAuthArgs() {
    const env = { ...loadDotEnv(root), ...process.env }
    const auth = config.auth || { mode: 'none' }
    const localStorage = {}
    const sessionStorage = {}
    const extraHeaders = {}

    if (auth.language?.storageKey && auth.language?.value) {
        localStorage[auth.language.storageKey] = auth.language.value
    }
    if (auth.mode === 'storage' && auth.storage) {
        for (const [k, raw] of Object.entries(auth.storage.localStorage || {})) {
            const val = typeof raw === 'object' && raw !== null ? (raw.valueEnv ? env[raw.valueEnv] : raw.value) : raw
            if (val !== undefined && val !== '') localStorage[k] = String(val)
        }
        for (const [k, raw] of Object.entries(auth.storage.sessionStorage || {})) {
            const val = typeof raw === 'object' && raw !== null ? (raw.valueEnv ? env[raw.valueEnv] : raw.value) : raw
            if (val !== undefined && val !== '') sessionStorage[k] = String(val)
        }
    }
    if (auth.mode === 'bearer' && env.AUTH_TOKEN) {
        extraHeaders.Authorization = `Bearer ${env.AUTH_TOKEN}`
        if (auth.storageKey) localStorage[auth.storageKey] = env.AUTH_TOKEN
    }
    const extra = []
    if (Object.keys(localStorage).length || Object.keys(sessionStorage).length) {
        extra.push('--storage', JSON.stringify({ localStorage, sessionStorage }))
    }
    if (Object.keys(extraHeaders).length) {
        extra.push('--extra-headers', JSON.stringify(extraHeaders))
    }
    return extra
}

const directAuthArgs = resolveDirectAuthArgs()
const apiPrefixes = Array.isArray(config.apiPrefixes) && config.apiPrefixes.length ? config.apiPrefixes.join(',') : '/api/'
const authPrefixes = Array.isArray(config.authPrefixes) && config.authPrefixes.length ? config.authPrefixes.join(',') : '/auth/'

const report = []
const failed = []

for (const [i, s] of surfaces.entries()) {
    const output = path.join(outDir, `${s.slug}.html`)
    if (!force && fs.existsSync(output) && fs.statSync(output).size > config.snapshot.minBytes) {
        const html = fs.readFileSync(output, 'utf8')
        const { sha256 } = normalizeHtmlForHash(html)
        const bytes = fs.statSync(output).size
        if (!jsonOut) console.log(`[${i + 1}/${surfaces.length}] ${s.slug} 已存在，跳过`)
        report.push({ slug: s.slug, skipped: true, ok: true, output, bytes, sha256 })
        continue
    }

    const cmd = [
        'node',
        path.join(here, 'snapshot.ts'),
        '--url',
        urlOf(s, config),
        '--output',
        output,
        '--wait',
        String(s.wait ?? config.snapshot.wait),
        '--viewport',
        viewportOf(s, config),
        '--timeout',
        String(s.timeout ?? config.snapshot.timeout),
        '--slug',
        s.slug,
        '--api-prefixes',
        apiPrefixes,
        '--auth-prefixes',
        authPrefixes,
    ]
    if (s.inlineCanvas !== false && config.snapshot.inlineCanvas !== false) cmd.push('--inline-canvas')
    if (s.steps?.length) cmd.push('--steps', JSON.stringify(s.steps))
    if (s.failApi) cmd.push('--fail-api')
    if (s.delayApi) cmd.push('--delay-api', String(s.delayApi))
    if (s.waitUntil) cmd.push('--wait-until', s.waitUntil)
    if (s.htmlClass) cmd.push('--html-class', s.htmlClass)
    if (s.removeFixed) cmd.push('--remove-fixed')
    if (s.removeSelectors) cmd.push('--remove-selectors', s.removeSelectors)
    if (s.fullHeight) cmd.push('--full-height')
    if (s.authScript || config.auth?.authScript) {
        cmd.push('--auth-script', path.resolve(root, s.authScript || config.auth.authScript))
    }
    if (!s.port && directAuthArgs.length) cmd.push(...directAuthArgs)

    const started = Date.now()
    const res = await new Promise((resolve) => {
        const child = spawn(cmd[0], cmd.slice(1), {
            stdio: ['ignore', 'pipe', 'pipe'],
            env: { ...process.env, SNAPSHOT_DEPS_ROOT: depsRoot },
        })
        let stdout = ''
        let stderr = ''
        child.stdout.on('data', (d) => {
            stdout += d.toString()
        })
        child.stderr.on('data', (d) => {
            stderr += d.toString()
        })
        child.on('exit', (code) => resolve({ code: code ?? 1, stdout, stderr }))
        child.on('error', (err) => resolve({ code: 1, stdout, stderr: err.message }))
    })

    const durationMs = Date.now() - started
    const size = fs.existsSync(output) ? fs.statSync(output).size : 0
    const ok = res.code === 0 && size > config.snapshot.minBytes
    if (ok) {
        const html = fs.readFileSync(output, 'utf8')
        const { sha256 } = normalizeHtmlForHash(html)
        if (!jsonOut) {
            console.log(`[${i + 1}/${surfaces.length}] ${s.slug} ${(size / 1024).toFixed(0)}KB (${durationMs}ms)`)
            if (verbose && res.stdout.trim()) console.log(res.stdout.trim())
        }
        report.push({ slug: s.slug, ok: true, output, bytes: size, sha256, durationMs })
    } else {
        if (fs.existsSync(output) && size <= config.snapshot.minBytes) {
            fs.unlinkSync(output)
        }
        const diag = (res.stderr || res.stdout || '').trim().split(/\r?\n/).slice(-6).join(' | ')
        if (!jsonOut) {
            console.error(`[${i + 1}/${surfaces.length}] ${s.slug} FAIL (code=${res.code}, bytes=${size})`)
            if (diag) console.error(`   ${diag}`)
            if (verbose && res.stdout.trim()) console.error(res.stdout.trim())
        }
        failed.push(s.slug)
        report.push({ slug: s.slug, ok: false, code: res.code, bytes: size, durationMs, error: diag })
    }
}

if (jsonOut) {
    console.log(JSON.stringify({ ok: failed.length === 0, failed, results: report }, null, 2))
} else if (failed.length) {
    console.error(`失败 ${failed.length} 项：${failed.join(' ')}`)
}
if (failed.length) process.exit(1)
