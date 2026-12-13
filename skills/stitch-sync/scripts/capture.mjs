// 批量抓取界面快照：按 surfaces.json 逐条调用 snapshot.ts。
// 用法（在项目根或任意子目录执行）：
//   node ~/.claude/skills/stitch-sync/scripts/capture.mjs [slug...] [--force] [--out 目录]
// 输出默认 .stitch/designs/surfaces/<slug>.html，路径由 .stitch/config.json 决定。
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { loadConfig } from './lib/config.mjs'

const here = path.dirname(fileURLToPath(import.meta.url))
const { root, config, surfacesFile, snapshotsDir, depsRoot } = loadConfig()
const args = process.argv.slice(2)
const force = args.includes('--force')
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

function urlOf(surface) {
    if (surface.url) return surface.url
    const base = surface.port ? `http://127.0.0.1:${surface.port}` : config.devServer.replace(/\/$/, '')
    return `${base}/#/${surface.route ?? ''}`
}

let failed = []
for (const [i, s] of surfaces.entries()) {
    const output = path.join(outDir, `${s.slug}.html`)
    if (!force && fs.existsSync(output) && fs.statSync(output).size > config.snapshot.minBytes) {
        console.log(`[${i + 1}/${surfaces.length}] ${s.slug} 已存在，跳过`)
        continue
    }
    const steps = s.steps?.length ? ['--steps', JSON.stringify(s.steps)] : []
    const api = s.failApi ? ['--fail-api'] : []
    if (s.delayApi) api.push('--delay-api', String(s.delayApi))
    if (s.waitUntil) api.push('--wait-until', s.waitUntil)
    const cmd = [
        'node',
        path.join(here, 'snapshot.ts'),
        '--url',
        urlOf(s),
        '--output',
        output,
        '--wait',
        String(config.snapshot.wait),
        '--viewport',
        s.viewport ?? `${config.canvas.defaultWidth}x${config.canvas.defaultHeight}`,
        '--timeout',
        String(config.snapshot.timeout),
        '--slug',
        s.slug,
        ...steps,
        ...api,
    ]
    const started = Date.now()
    const code = await new Promise((resolve) => {
        const child = spawn(cmd[0], cmd.slice(1), {
            stdio: 'ignore',
            env: { ...process.env, SNAPSHOT_DEPS_ROOT: depsRoot, SNAPSHOT_PROJECT_ROOT: root },
        })
        child.on('exit', resolve)
    })
    const size = fs.existsSync(output) ? fs.statSync(output).size : 0
    const ok = code === 0 && size > config.snapshot.minBytes
    if (!ok && fs.existsSync(output)) fs.rmSync(output)
    if (!ok) failed.push(s.slug)
    console.log(
        `[${i + 1}/${surfaces.length}] ${s.slug} ${ok ? 'OK' : 'FAIL'} ${(size / 1e6).toFixed(2)}MB ${((Date.now() - started) / 1000).toFixed(0)}s`,
    )
}
console.log(`完成，失败 ${failed.length} 个${failed.length ? `：${failed.join(', ')}` : ''}`)
process.exit(failed.length ? 1 : 0)
