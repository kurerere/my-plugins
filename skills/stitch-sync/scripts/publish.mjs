// 上传界面快照到 Stitch，并刷新 .stitch/metadata.json 基线。
// 前置：宿主已配置 Stitch MCP 与凭证，并以 STITCH_MCP_URL 提供端点；本技能不负责 MCP 配置。
// 用法（在项目根或任意子目录执行）：
//   node ~/.claude/skills/stitch-sync/scripts/publish.mjs [slug...] [--design] [--shots 目录] [--dry-run]
import fs from 'node:fs'
import path from 'node:path'

import { loadConfig, projectRequire } from './lib/config.mjs'

const { root, config, surfacesFile, metadataFile, snapshotsDir, designFile, depsRoot, mcpUrl } = loadConfig()
const args = process.argv.slice(2)
const dryRun = args.includes('--dry-run')
const withDesign = args.includes('--design')
const shotsIdx = args.indexOf('--shots')
const shots = shotsIdx >= 0 ? path.resolve(args[shotsIdx + 1]) : snapshotsDir
const only = args.filter((a, i) => !a.startsWith('--') && (shotsIdx < 0 || i !== shotsIdx + 1))
if (!fs.existsSync(surfacesFile)) {
    console.error(`缺少 surface 清单：${surfacesFile}`)
    process.exit(1)
}
const surfaces = JSON.parse(fs.readFileSync(surfacesFile, 'utf8'))
const targets = surfaces.filter((s) => !only.length || only.includes(s.slug))
if (only.length && !targets.length) {
    console.error(`slug 未匹配：${only.join(' ')}`)
    process.exit(1)
}

const old = fs.existsSync(metadataFile)
    ? JSON.parse(fs.readFileSync(metadataFile, 'utf8'))
    : { screens: [], overlays: [] }
const projectId = config.projectId || old.projectId
if (!projectId) {
    console.error('缺少 Stitch 项目 ID：在 .stitch/config.json 填写 projectId')
    process.exit(1)
}
const oldScreens = Array.isArray(old.screens) ? old.screens : []
const oldOverlays = Array.isArray(old.overlays) ? old.overlays : []
const oldBySlug = Object.fromEntries(oldScreens.map((s) => [s.slug, s]))
const localBySlug = Object.fromEntries(
    oldScreens.filter((s) => s.localComponent).map((s) => [s.slug, s.localComponent]),
)

// 界面在 Stitch 项目中的文件路径：默认遵循官方 screens/<slug>/index.html。
// 项目可按页面/局部界面分别配置，或在 surface 条目里用 sourceUri 覆盖。
const sourceUriOf = (s) => {
    const template =
        s.sourceUri ||
        (typeof config.sourceUri === 'string'
            ? config.sourceUri
            : s.category === 'page'
              ? config.sourceUri.page
              : config.sourceUri.overlay)
    return template.replace('{slug}', s.slug)
}
const widthOf = (s) =>
    s.viewport === config.canvas.mobileViewport ? config.canvas.mobileWidth : config.canvas.defaultWidth

// Stitch MCP 由宿主提供，技能只读取宿主注入的端点，不写入配置、不管理凭证。
if (!mcpUrl && !dryRun) {
    console.error('未配置 Stitch MCP：请由宿主提供 STITCH_MCP_URL；技能不负责 MCP 与凭证配置')
    process.exit(1)
}
let URL
let sid = null
const post = async (payload) => {
    const res = await fetch(URL, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            Accept: 'application/json, text/event-stream',
            ...(sid ? { 'Mcp-Session-Id': sid } : {}),
        },
        body: JSON.stringify(payload),
    })
    sid = res.headers.get('mcp-session-id') || sid
    const text = await res.text()
    const line = text.split('\n').find((l) => l.startsWith('data: '))
    return JSON.parse(line ? line.slice(6) : text)
}
// MCP 工具名由宿主决定，按后缀解析，避免绑定某个网关的命名前缀。
const tools = new Map()
async function connect() {
    URL = mcpUrl
    sid = null
    await post({
        jsonrpc: '2.0',
        id: 1,
        method: 'initialize',
        params: {
            protocolVersion: '2025-06-18',
            capabilities: {},
            clientInfo: { name: 'stitch-sync', version: '1' },
        },
    })
    await post({ jsonrpc: '2.0', method: 'notifications/initialized' }).catch(() => {})
    const names = []
    let cursor
    do {
        const listed = await post({
            jsonrpc: '2.0',
            id: 2,
            method: 'tools/list',
            params: cursor ? { cursor } : {},
        })
        names.push(...(listed.result?.tools || []).map((tool) => tool.name))
        cursor = listed.result?.nextCursor
    } while (cursor)
    for (const base of ['file_save', 'canvas_list', 'canvas_add', 'file_get']) {
        const found = names.find((name) => name === base || name.endsWith(`__${base}`))
        if (found) tools.set(base, found)
    }
    if (!tools.has('file_save')) throw new Error(`Stitch MCP 未暴露 file_save：${URL}`)
}
let rid = 10
const callOnce = async (name, arguments_) => {
    const res = await post({
        jsonrpc: '2.0',
        id: ++rid,
        method: 'tools/call',
        params: { name: tools.get(name) || name, arguments: arguments_ },
    })
    if (res.error) throw new Error(`${name}: ${JSON.stringify(res.error)}`)
    const text = (res.result?.content || [])
        .filter((c) => c.type === 'text')
        .map((c) => c.text)
        .join('\n')
    return text ? JSON.parse(text) : res.result?.structuredContent
}
// 上游偶发 503：file_save 幂等，可重试；canvas_add 非幂等，失败交给人工重跑。
const call = async (name, arguments_) => {
    const attempts = name === 'file_save' ? 5 : 1
    let last
    for (let i = 1; i <= attempts; i++) {
        try {
            return await callOnce(name, arguments_)
        } catch (e) {
            last = e
            if (i === attempts) break
            const wait = 1500 * i
            console.warn(`   ↻ ${name} 失败（${e.message.slice(0, 80)}），${wait}ms 后重试 ${i}/${attempts - 1}`)
            await new Promise((r) => setTimeout(r, wait))
        }
    }
    throw last
}

const FONT = /@font-face\s*\{[^{}]*\}/gs
const FONT_LINK = config.fonts?.googleFontsUrl || ''
    ? `    <link rel="stylesheet" href="${config.fonts.googleFontsUrl}">\n`
    : ''
const stripFonts = (html) => html.replace(FONT, '')
// Stitch 画布预览没有本地字体文件，剥离 @font-face 后可用外链补回同一字体族
const ensureFontLink = (html) => {
    if (!FONT_LINK || html.includes('fonts.googleapis.com')) return html
    const anchor = '<style id="extracted-cssom-bundle">'
    return html.includes(anchor) ? html.replace(anchor, FONT_LINK + anchor) : html.replace('</head>', FONT_LINK + '</head>')
}

let existingNodes = []
let nodeByUri = new Map()
if (!dryRun) {
    await connect()
    // 已存在的画布节点按 sourceUri 复用，避免重复上传时叠加副本
    let pageToken
    do {
        const page = await call('canvas_list', {
            projectId: `projects/${projectId}`,
            pageSize: 100,
            ...(pageToken ? { pageToken } : {}),
        })
        existingNodes.push(...(page.canvasNodes || []))
        pageToken = page.nextPageToken
    } while (pageToken)
    nodeByUri = new Map(existingNodes.filter((n) => n.sourceType === 'SCREEN').map((n) => [n.sourceUri, n]))
}

// 画布布局：已有节点保持原坐标；新页面接在全部现有内容下方；其余界面按列排布。
// 新建节点前先量出快照实际高度，避免卡片裁切。
const isKnown = (s) => Boolean(oldBySlug[s.slug]?.canvasNodeId || nodeByUri.get(sourceUriOf(s)))
const heights = new Map()
const pending = targets.filter((s) => !isKnown(s))
if (pending.length && !dryRun) {
    const module_ = projectRequire(depsRoot)('puppeteer')
    const puppeteer = module_.default ?? module_
    const browser = await puppeteer.launch({ headless: true })
    try {
        for (const s of pending) {
            const file = path.join(shots, `${s.slug}.html`)
            if (!fs.existsSync(file)) continue
            const page = await browser.newPage()
            await page.setViewport({ width: widthOf(s), height: config.canvas.defaultHeight })
            await page.goto(`file://${file}`, { waitUntil: 'load', timeout: 30_000 })
            heights.set(s.slug, await page.evaluate(() => document.documentElement.scrollHeight))
            await page.close()
        }
    } finally {
        await browser.close()
    }
}
const COLS = config.canvas.columns
const occupiedBottom = Math.max(
    0,
    ...existingNodes.filter((n) => n.sourceType === 'SCREEN').map((n) => n.y + n.height),
)
let cursorY = Math.ceil((occupiedBottom + config.canvas.topGap) / 100) * 100
const pageLayout = new Map()
const pageWidth = config.canvas.pageWidth ?? config.canvas.mobileWidth
for (const s of targets.filter((s) => s.category === 'page' && !isKnown(s))) {
    const h = heights.get(s.slug) || config.canvas.defaultHeight
    pageLayout.set(s.slug, { x: 0, y: cursorY, width: pageWidth, height: h })
    cursorY += h + config.canvas.pageGap
}
const overlayLayout = new Map()
const flow = targets
    .filter((s) => s.category !== 'page' && !isKnown(s))
    .sort(
        (a, b) =>
            config.canvas.overlayOrder.indexOf(a.category) - config.canvas.overlayOrder.indexOf(b.category),
    )
for (let i = 0; i < flow.length; i += COLS.length) {
    const row = []
    for (let c = 0; c < COLS.length && i + c < flow.length; c++) {
        const s = flow[i + c]
        const w = widthOf(s)
        const h = heights.get(s.slug) || config.canvas.defaultHeight
        row.push({ s, w, h })
        overlayLayout.set(s.slug, { x: COLS[c], y: cursorY, width: w, height: h })
    }
    cursorY += Math.max(...row.map((r) => r.h)) + config.canvas.pageGap
}

if (dryRun) {
    for (const [i, s] of targets.entries()) {
        const shot = path.join(shots, `${s.slug}.html`)
        const layout = pageLayout.get(s.slug) || overlayLayout.get(s.slug)
        console.log(
            `[${i + 1}/${targets.length}] ${s.slug} ${fs.existsSync(shot) ? 'shot' : 'NO-SHOT'} ${sourceUriOf(s)} ${layout ? `${layout.width}x${layout.height}@${layout.x},${layout.y}` : 'keep'}`,
        )
    }
    console.log(`dry-run：${targets.length} 个目标，projectId=${projectId}`)
    process.exit(0)
}

const result = []
for (const [i, s] of targets.entries()) {
    const shot = path.join(shots, `${s.slug}.html`)
    if (!fs.existsSync(shot)) {
        console.log(`[${i + 1}/${targets.length}] ${s.slug} 缺少快照，跳过`)
        continue
    }
    const html = ensureFontLink(stripFonts(fs.readFileSync(shot, 'utf8')))
    const sourceUri = sourceUriOf(s)
    const saved = await call('file_save', {
        projectId: `projects/${projectId}`,
        files: [{ path: sourceUri, content: html, mimeType: 'text/html' }],
    })
    const entry = saved.fileEntries[0]
    const reused = nodeByUri.get(sourceUri)
    let node = oldBySlug[s.slug]?.canvasNodeId || reused?.name.split('/').pop() || null
    let canvas =
        oldBySlug[s.slug]?.canvas ||
        (reused ? { x: reused.x, y: reused.y, width: reused.width, height: reused.height } : null)
    if (!node) {
        const layout = pageLayout.get(s.slug) || overlayLayout.get(s.slug)
        const added = await call('canvas_add', {
            projectId: `projects/${projectId}`,
            sourceUri,
            sourceType: 'SCREEN',
            deviceType: layout.width === config.canvas.mobileWidth ? 'MOBILE' : 'DESKTOP',
            title: s.title,
            x: layout.x,
            y: layout.y,
            width: layout.width,
            height: layout.height,
        })
        node = added.name?.split('/').pop() || added.canvasNodeId || added.id
        canvas = layout
    }
    console.log(
        `[${i + 1}/${targets.length}] ${s.slug} ${(html.length / 1024).toFixed(0)}KB etag=${entry.etag.slice(1, 11)} node=${node}`,
    )
    result.push({
        ...s,
        sourceUri,
        canvasNodeId: node,
        canvas,
        file: { bytes: Number(entry.contentSizeBytes), etag: entry.etag.replaceAll('"', '') },
    })
}

// 局部上传时保留其余条目的原有基线，避免越传越少。
const byResult = new Map(result.map((r) => [r.slug, r]))
const prevScreens = new Map(oldScreens.map((s) => [s.slug, s]))
const prevOverlays = new Map(oldOverlays.map((s) => [s.slug, s]))
const meta = {
    projectId,
    title: config.title || old.title,
    projectType: config.projectType || old.projectType,
    deviceType: config.deviceType || old.deviceType,
    lastSyncTime: new Date().toISOString(),
    direction: old.direction || 'stitch-to-code',
    notes: old.notes,
    designSystem: old.designSystem,
    screens: surfaces
        .filter((s) => s.category === 'page')
        .map((s) => {
            const r = byResult.get(s.slug)
            if (!r) return prevScreens.get(s.slug)
            return {
                slug: r.slug,
                label: `/${r.route}`,
                routeKey: oldBySlug[r.slug]?.routeKey || r.slug,
                sourceUri: r.sourceUri,
                canvasNodeId: r.canvasNodeId,
                canvas: r.canvas,
                file: r.file,
                ...(localBySlug[r.slug] ? { localComponent: localBySlug[r.slug] } : {}),
            }
        })
        .filter(Boolean),
    overlays: surfaces
        .filter((s) => s.category !== 'page')
        .map((s) => {
            const r = byResult.get(s.slug)
            if (!r) return prevOverlays.get(s.slug)
            return {
                slug: r.slug,
                title: r.title,
                category: r.category,
                route: r.route,
                sourceUri: r.sourceUri,
                canvasNodeId: r.canvasNodeId,
                canvas: r.canvas,
                file: r.file,
            }
        })
        .filter(Boolean),
}
if (withDesign) {
    if (!designFile || !fs.existsSync(designFile)) {
        console.error('未找到设计系统文件：在 .stitch/config.json 配置 designFile 或创建 .stitch/DESIGN.md')
        process.exit(1)
    }
    const content = fs.readFileSync(designFile, 'utf8')
    const designPath = path.relative(root, designFile).split(path.sep).join('/')
    await call('file_save', {
        projectId: `projects/${projectId}`,
        files: [{ path: designPath, content, mimeType: 'text/markdown' }],
    })
    const saved = await call('file_get', { projectId: `projects/${projectId}`, paths: [designPath] })
    const file = saved.fileEntries?.[0]
    meta.designSystem = {
        ...(old.designSystem || {}),
        sourceFile: path.basename(designFile),
        sourceUri: designPath,
        bytes: Buffer.byteLength(content, 'utf8'),
        ...(file?.etag ? { etag: String(file.etag).replace(/"/g, '') } : {}),
    }
    console.log(`已同步设计系统文件（${meta.designSystem.bytes} 字节）`)
}
fs.writeFileSync(metadataFile, JSON.stringify(meta, null, 1) + '\n')
console.log(`完成：${meta.screens.length} 个页面、${meta.overlays.length} 个局部界面`)
