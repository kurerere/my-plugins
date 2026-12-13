// 上传界面快照到 Stitch，并维护 .stitch/metadata.json 与基线缓存。
// 支持双通道：
//   1. 宿主原生 stitch__* MCP 工具（默认或 --plan）：生成 .stitch/cache/push-plan.json，执行后用 --record 写回基线；
//   2. 直连 HTTP MCP（环境变量 STITCH_MCP_URL）：脚本直接调用 file_list / canvas_list / file_save / canvas_add / canvas_resize。
// 用法：
//   node <skill-dir>/scripts/publish.mjs [slug...] [--dry-run] [--plan] [--design] [--force] [--no-measure]
//   node <skill-dir>/scripts/publish.mjs --remote-files <json> [--plan] [--design]
//   node <skill-dir>/scripts/publish.mjs --record <result.json | ->
import fs from 'node:fs'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

import {
    deviceTypeOf,
    indexMetadata,
    loadConfig,
    normalizeHtmlForHash,
    pageWidthOf,
    prepareHtmlForStitch,
    projectRequire,
    sourceUriOf,
    widthOf,
} from './lib/config.mjs'
import { createMcpClient } from './lib/mcp-client.mjs'

const {
    root,
    config,
    surfacesFile,
    metadataFile,
    snapshotsDir,
    cacheDir,
    designFile,
    depsRoot,
    mcpUrl,
} = loadConfig()

const args = process.argv.slice(2)
const hasFlag = (f) => args.includes(f)
const getArg = (f) => {
    const i = args.indexOf(f)
    return i >= 0 ? args[i + 1] : undefined
}

const dryRun = hasFlag('--dry-run')
const forcePlan = hasFlag('--plan')
const withDesign = hasFlag('--design')
const force = hasFlag('--force')
const noMeasure = hasFlag('--no-measure')
const shotsArg = getArg('--shots')
const shots = shotsArg ? path.resolve(shotsArg) : snapshotsDir
const remoteFilesArg = getArg('--remote-files')
const recordArg = getArg('--record')

const valueFlags = new Set(['--shots', '--remote-files', '--record'])
const only = args.filter((a, i) => !a.startsWith('--') && !(i > 0 && valueFlags.has(args[i - 1])))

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
const projectId = String(config.projectId || old.projectId || '').replace(/^projects\//, '')
if (!projectId) {
    console.error('缺少 Stitch 项目 ID：在 .stitch/config.json 填写 projectId')
    process.exit(1)
}

const { bySlug: oldBySlug } = indexMetadata(old)
const cleanEtag = (e) => (e ? String(e).replaceAll('"', '') : undefined)
const strongEtag = (e) => {
    if (!e) return undefined
    const raw = String(e).trim()
    if (!raw) return undefined
    if (/^(?:W\/)?".*"$/.test(raw)) return raw
    return `"${raw.replaceAll('"', '')}"`
}

const preparedDir = path.join(cacheDir, 'prepared')
const baselinesDir = path.join(cacheDir, 'baselines')
fs.mkdirSync(preparedDir, { recursive: true })
fs.mkdirSync(baselinesDir, { recursive: true })

function writeBaselineCache(slug, html) {
    const { normalized, sha256 } = normalizeHtmlForHash(html)
    fs.writeFileSync(path.join(baselinesDir, `${slug}.html`), normalized, 'utf8')
    return sha256
}

function buildUpdatedMetadata({ savedByPath, addedByUri, resizedByNodeId, designResult }) {
    const oldScreens = Array.isArray(old.screens) ? old.screens : []
    const oldOverlays = Array.isArray(old.overlays) ? old.overlays : []
    const prevScreens = new Map(oldScreens.map((s) => [s.slug, s]))
    const prevOverlays = new Map(oldOverlays.map((s) => [s.slug, s]))

    const updateEntry = (s, prev) => {
        const uri = sourceUriOf(s, config)
        const saved = savedByPath.get(uri)
        const added = addedByUri.get(uri)
        const prevNodeId = prev?.canvasNodeId || oldBySlug.get(s.slug)?.canvasNodeId || null
        const nodeId = added?.canvasNodeId || prevNodeId
        const resized = nodeId ? resizedByNodeId.get(nodeId) : null
        if (!saved && !added && !resized) return prev

        let canvas = prev?.canvas || null
        if (added?.canvas) canvas = added.canvas
        if (resized) {
            canvas = {
                ...(canvas || { x: 0, y: 0 }),
                width: resized.width ?? canvas?.width,
                height: resized.height ?? canvas?.height,
            }
        }

        const preparedPath = path.join(preparedDir, `${s.slug}.html`)
        const shotPath = path.join(shots, `${s.slug}.html`)
        let sha256 = saved?.sha256 || prev?.file?.sha256
        if (fs.existsSync(preparedPath)) {
            sha256 = writeBaselineCache(s.slug, fs.readFileSync(preparedPath, 'utf8'))
        } else if (fs.existsSync(shotPath)) {
            sha256 = writeBaselineCache(s.slug, prepareHtmlForStitch(fs.readFileSync(shotPath, 'utf8'), config))
        }

        const fileInfo = saved
            ? {
                  bytes: Number(saved.bytes ?? prev?.file?.bytes ?? 0),
                  etag: cleanEtag(saved.etag) || prev?.file?.etag,
                  ...(sha256 ? { sha256 } : {}),
              }
            : prev?.file

        if (s.category === 'page') {
            return {
                slug: s.slug,
                label: prev?.label || `/${String(s.route || '').replace(/^\/+/, '')}`,
                routeKey: prev?.routeKey || s.slug,
                sourceUri: uri,
                canvasNodeId: nodeId,
                canvas,
                file: fileInfo,
                ...(s.localComponent || prev?.localComponent
                    ? { localComponent: s.localComponent || prev.localComponent }
                    : {}),
            }
        }
        return {
            slug: s.slug,
            title: s.title,
            category: s.category,
            route: s.route,
            sourceUri: uri,
            canvasNodeId: nodeId,
            canvas,
            file: fileInfo,
            ...(s.localComponent || prev?.localComponent
                ? { localComponent: s.localComponent || prev.localComponent }
                : {}),
        }
    }

    const meta = {
        projectId,
        title: config.title || old.title,
        projectType: config.projectType || old.projectType || 'DESIGN_V2',
        deviceType: config.deviceType || old.deviceType || 'DESKTOP',
        lastSyncTime: new Date().toISOString(),
        direction: old.direction || 'bidirectional',
        ...(old.notes ? { notes: old.notes } : {}),
        designSystem: designResult ? { ...(old.designSystem || {}), ...designResult } : old.designSystem,
        screens: surfaces
            .filter((s) => s.category === 'page')
            .map((s) => updateEntry(s, prevScreens.get(s.slug)))
            .filter(Boolean),
        overlays: surfaces
            .filter((s) => s.category !== 'page')
            .map((s) => updateEntry(s, prevOverlays.get(s.slug)))
            .filter(Boolean),
    }
    return meta
}

// ---------- Mode 1: --record 写回 Native MCP 工具调用结果 ----------
if (recordArg) {
    const rawText = recordArg === '-' ? fs.readFileSync(0, 'utf8') : fs.readFileSync(path.resolve(recordArg), 'utf8')
    const rec = JSON.parse(rawText)

    const savedByPath = new Map()
    const pushSaved = (entry) => {
        if (!entry) return
        const p = entry.path || entry.sourceUri
        if (!p) return
        savedByPath.set(p, {
            path: p,
            etag: cleanEtag(entry.etag),
            bytes: Number(entry.contentSizeBytes ?? entry.bytes ?? 0),
            sha256: entry.sha256,
        })
    }
    for (const f of rec.savedFiles || []) pushSaved(f)
    for (const resp of rec.savedFileResponses || []) {
        for (const f of resp?.fileEntries || []) pushSaved(f)
    }

    const addedByUri = new Map()
    for (const n of rec.addedNodes || []) {
        const uri = n.sourceUri
        const nodeId = n.canvasNodeId || n.id || (n.name ? String(n.name).split('/').pop() : null)
        if (!uri || !nodeId) continue
        const canvas = n.canvas || (n.width && n.height ? { x: n.x ?? 0, y: n.y ?? 0, width: n.width, height: n.height } : null)
        addedByUri.set(uri, { canvasNodeId: nodeId, canvas })
    }

    const resizedByNodeId = new Map()
    for (const r of rec.resizedNodes || []) {
        const nodeId = r.canvasNodeId || r.nodeId || (r.name ? String(r.name).split('/').pop() : null)
        if (!nodeId) continue
        resizedByNodeId.set(nodeId, { width: r.width, height: r.height })
    }

    let designResult = null
    if (rec.designSystem) {
        designResult = {
            ...rec.designSystem,
            ...(rec.designSystem.etag ? { etag: cleanEtag(rec.designSystem.etag) } : {}),
        }
    } else if (designFile) {
        const designRel = path.relative(root, designFile).split(path.sep).join('/')
        const savedDs = savedByPath.get(designRel)
        const addedDs = addedByUri.get(designRel)
        if (savedDs || addedDs) {
            designResult = {
                sourceFile: path.basename(designFile),
                sourceUri: designRel,
                bytes: savedDs?.bytes || old.designSystem?.bytes || 0,
                ...(savedDs?.etag ? { etag: savedDs.etag } : {}),
                ...(addedDs?.canvasNodeId ? { canvasNodeId: addedDs.canvasNodeId } : {}),
            }
        }
    }

    const meta = buildUpdatedMetadata({ savedByPath, addedByUri, resizedByNodeId, designResult })
    fs.writeFileSync(metadataFile, JSON.stringify(meta, null, 2) + '\n')
    console.log(`已写回基线 ${metadataFile}：${meta.screens.length} 个页面、${meta.overlays.length} 个局部界面`)
    process.exit(0)
}

// ---------- 读取远端基线（若有）以做乐观并发冲突检测 ----------
const remoteFileByPath = new Map()
const remoteNodeByUri = new Map()

function ingestRemoteFilesJson(data) {
    const list = Array.isArray(data)
        ? data
        : data?.entries || data?.files || data?.fileEntries || []
    for (const item of list) {
        if (!item?.path) continue
        remoteFileByPath.set(item.path, {
            path: item.path,
            etag: cleanEtag(item.etag),
            bytes: Number(item.contentSizeBytes ?? item.sizeBytes ?? item.bytes ?? 0),
        })
    }
}

if (remoteFilesArg) {
    ingestRemoteFilesJson(JSON.parse(fs.readFileSync(path.resolve(remoteFilesArg), 'utf8')))
}

const useDirectMcp = Boolean(mcpUrl) && !dryRun && !forcePlan
let client = null
if (useDirectMcp) {
    client = createMcpClient(mcpUrl)
    await client.connect()
    // 拉取 canvas_list 与 file_list
    let canvasPage
    do {
        const page = await client.call('canvas_list', {
            projectId: `projects/${projectId}`,
            pageSize: 100,
            ...(canvasPage ? { pageToken: canvasPage } : {}),
        })
        for (const n of page.canvasNodes || []) {
            remoteNodeByUri.set(`${n.sourceType || 'SCREEN'}:${n.sourceUri}`, n)
        }
        canvasPage = page.nextPageToken
    } while (canvasPage)

    if (client.tools.has('file_list')) {
        let filePage
        do {
            const page = await client.call('file_list', {
                projectId: `projects/${projectId}`,
                pageSize: 200,
                ...(filePage ? { pageToken: filePage } : {}),
            })
            ingestRemoteFilesJson(page)
            filePage = page.nextPageToken
        } while (filePage)
    }
}

// ---------- 准备待上传 HTML 与冲突检测 ----------
const preparedTargets = []
const conflicts = []
const missingShots = []

for (const s of targets) {
    const shot = path.join(shots, `${s.slug}.html`)
    if (!fs.existsSync(shot)) {
        missingShots.push(s.slug)
        continue
    }
    const rawHtml = fs.readFileSync(shot, 'utf8')
    const html = prepareHtmlForStitch(rawHtml, config)
    const { sha256 } = normalizeHtmlForHash(html)
    const sourceUri = sourceUriOf(s, config)
    const oldEntry = oldBySlug.get(s.slug)
    const remoteFile = remoteFileByPath.get(sourceUri)

    const baseEtag = cleanEtag(oldEntry?.file?.etag)

    if (!force && remoteFile?.etag && baseEtag && remoteFile.etag !== baseEtag) {
        conflicts.push({
            slug: s.slug,
            sourceUri,
            baselineEtag: baseEtag,
            remoteEtag: remoteFile.etag,
            reason: '远端 Stitch 文件已更新，直接上传将覆盖设计改动；请先执行 sync-pull.mjs diff 或传 --force',
        })
        continue
    }

    const preparedFile = path.join(preparedDir, `${s.slug}.html`)
    if (!dryRun) fs.writeFileSync(preparedFile, html, 'utf8')
    preparedTargets.push({
        surface: s,
        shot,
        preparedFile,
        html,
        sha256,
        bytes: Buffer.byteLength(html, 'utf8'),
        sourceUri,
        oldEntry,
    })
}

// ---------- 测量页面实际高度（新建与变更节点） ----------
const heights = new Map()
const needMeasure = preparedTargets.filter((t) => {
    if (dryRun || noMeasure) return false
    const existingNodeId = t.oldEntry?.canvasNodeId || remoteNodeByUri.get(`SCREEN:${t.sourceUri}`)?.name?.split('/').pop()
    if (!existingNodeId) return true
    if (!t.oldEntry?.canvas?.height) return true
    return t.sha256 !== t.oldEntry?.file?.sha256
})

if (needMeasure.length) {
    const module_ = projectRequire(depsRoot)('puppeteer')
    const puppeteer = module_.default ?? module_
    const browser = await puppeteer.launch({ headless: true, args: ['--no-sandbox', '--disable-setuid-sandbox'] })
    try {
        for (const t of needMeasure) {
            const page = await browser.newPage()
            const w = widthOf(t.surface, config)
            await page.setViewport({ width: w, height: config.canvas.defaultHeight })
            await page.goto(pathToFileURL(t.preparedFile).href, { waitUntil: 'load', timeout: 30_000 })
            heights.set(t.surface.slug, await page.evaluate(() => document.documentElement.scrollHeight))
            await page.close()
        }
    } finally {
        await browser.close()
    }
}

// ---------- 画布布局与 resize 计算 ----------
const isKnown = (t) =>
    Boolean(t.oldEntry?.canvasNodeId || remoteNodeByUri.get(`SCREEN:${t.sourceUri}`))

const existingNodes = [...remoteNodeByUri.values()]
const recordedBottom = Math.max(
    0,
    ...oldBySlug.values().map((e) => (e?.canvas ? (e.canvas.y || 0) + (e.canvas.height || 0) : 0)),
    ...existingNodes.filter((n) => n.sourceType === 'SCREEN').map((n) => (n.y || 0) + (n.height || 0)),
)
let cursorY = Math.ceil((recordedBottom + config.canvas.topGap) / 100) * 100

const pageLayout = new Map()
const pageW = pageWidthOf(config)
for (const t of preparedTargets.filter((x) => x.surface.category === 'page' && !isKnown(x))) {
    const w = t.surface.viewport ? widthOf(t.surface, config) : pageW
    const devType = deviceTypeOf(t.surface, config)
    const rawH = heights.get(t.surface.slug) || config.canvas.defaultHeight
    const h = devType === 'MOBILE' ? Math.max(rawH, 884) : rawH
    pageLayout.set(t.surface.slug, { x: 0, y: cursorY, width: w, height: h, deviceType: devType })
    cursorY += h + config.canvas.pageGap
}

const COLS = config.canvas.columns
const overlayLayout = new Map()
const flow = preparedTargets
    .filter((x) => x.surface.category !== 'page' && !isKnown(x))
    .sort(
        (a, b) =>
            config.canvas.overlayOrder.indexOf(a.surface.category) -
            config.canvas.overlayOrder.indexOf(b.surface.category),
    )

for (let i = 0; i < flow.length; i += COLS.length) {
    const row = []
    for (let c = 0; c < COLS.length && i + c < flow.length; c++) {
        const t = flow[i + c]
        const w = widthOf(t.surface, config)
        const devType = deviceTypeOf(t.surface, config)
        const rawH = heights.get(t.surface.slug) || config.canvas.defaultHeight
        const h = devType === 'MOBILE' ? Math.max(rawH, 884) : rawH
        row.push({ t, w, h, devType })
        overlayLayout.set(t.surface.slug, { x: COLS[c], y: cursorY, width: w, height: h, deviceType: devType })
    }
    cursorY += Math.max(...row.map((r) => r.h)) + config.canvas.pageGap
}

const resizeThreshold = config.canvas.resizeThreshold ?? 40
const canvasResizes = []
for (const t of preparedTargets) {
    const remoteNode = remoteNodeByUri.get(`SCREEN:${t.sourceUri}`)
    const nodeId = t.oldEntry?.canvasNodeId || remoteNode?.name?.split('/').pop()
    const recordedCanvas = t.oldEntry?.canvas || (remoteNode ? { width: remoteNode.width, height: remoteNode.height } : null)
    const measuredH = heights.get(t.surface.slug)
    if (!nodeId || !recordedCanvas?.height || !measuredH) continue
    const devType = deviceTypeOf(t.surface, config)
    const targetH = devType === 'MOBILE' ? Math.max(measuredH, 884) : measuredH
    if (Math.abs(targetH - recordedCanvas.height) > resizeThreshold) {
        canvasResizes.push({
            slug: t.surface.slug,
            args: {
                projectId: `projects/${projectId}`,
                nodeId,
                width: widthOf(t.surface, config),
                height: targetH,
                siblingReflowEnabled: true,
            },
        })
    }
}

// ---------- --dry-run 演练输出 ----------
if (dryRun) {
    for (const [i, s] of targets.entries()) {
        const shot = path.join(shots, `${s.slug}.html`)
        const layout = pageLayout.get(s.slug) || overlayLayout.get(s.slug)
        const c = conflicts.find((x) => x.slug === s.slug)
        const r = canvasResizes.find((x) => x.slug === s.slug)
        const status = c
            ? `CONFLICT(${c.baselineEtag} != ${c.remoteEtag})`
            : layout
              ? `new ${layout.width}x${layout.height}@${layout.x},${layout.y}`
              : r
                ? `resize ${r.args.width}x${r.args.height}`
                : 'keep'
        console.log(
            `[${i + 1}/${targets.length}] ${s.slug} ${fs.existsSync(shot) ? 'shot' : 'NO-SHOT'} ${sourceUriOf(s, config)} ${status}`,
        )
    }
    console.log(`dry-run：${targets.length} 个目标，projectId=${projectId}，冲突 ${conflicts.length} 项`)
    process.exit(conflicts.length && !force ? 2 : 0)
}

// ---------- 设计系统文件准备 ----------
let designPlan = null
if (withDesign) {
    if (!designFile || !fs.existsSync(designFile)) {
        console.error('未找到设计系统文件：在 .stitch/config.json 配置 designFile 或创建 .stitch/DESIGN.md')
        process.exit(1)
    }
    const content = fs.readFileSync(designFile, 'utf8')
    const designPath = path.relative(root, designFile).split(path.sep).join('/')
    const remoteDesign = remoteFileByPath.get(designPath)
    const baseDsEtag = cleanEtag(old.designSystem?.etag)
    if (!force && remoteDesign?.etag && baseDsEtag && remoteDesign.etag !== baseDsEtag) {
        conflicts.push({
            slug: 'DESIGN_SYSTEM',
            sourceUri: designPath,
            baselineEtag: baseDsEtag,
            remoteEtag: remoteDesign.etag,
            reason: '远端 DESIGN.md 已变更，请先比对或传 --force',
        })
    } else {
        const existingDsNode =
            old.designSystem?.canvasNodeId ||
            remoteNodeByUri.get(`DESIGN_SYSTEM:${designPath}`)?.name?.split('/').pop() ||
            null
        designPlan = {
            sourceFile: path.basename(designFile),
            sourceUri: designPath,
            bytes: Buffer.byteLength(content, 'utf8'),
            fileSave: {
                projectId: `projects/${projectId}`,
                files: [
                    {
                        path: designPath,
                        mimeType: 'text/markdown',
                        localFile: designFile,
                        ...(!force && baseDsEtag ? { etag: strongEtag(baseDsEtag) } : {}),
                    },
                ],
            },
            canvasAdd: existingDsNode
                ? null
                : {
                      projectId: `projects/${projectId}`,
                      sourceUri: designPath,
                      sourceType: 'DESIGN_SYSTEM',
                      title: 'Design System',
                      requestId: `stitch-sync-${projectId}-design-system`,
                  },
        }
    }
}

// ---------- Mode 2: 计划模式（宿主原生 stitch__* MCP 工具通道） ----------
if (!useDirectMcp) {
    const fileSaveBatches = []
    let batch = []
    let batchBytes = 0
    for (const t of preparedTargets) {
        if (batch.length >= 10 || (batch.length && batchBytes + t.bytes > 2 * 1024 * 1024)) {
            fileSaveBatches.push(batch)
            batch = []
            batchBytes = 0
        }
        batch.push({
            slug: t.surface.slug,
            path: t.sourceUri,
            mimeType: 'text/html',
            preparedFile: t.preparedFile,
            bytes: t.bytes,
            sha256: t.sha256,
            ...(!force && t.oldEntry?.file?.etag ? { etag: strongEtag(t.oldEntry.file.etag) } : {}),
        })
        batchBytes += t.bytes
    }
    if (batch.length) fileSaveBatches.push(batch)

    const canvasAdd = []
    for (const t of preparedTargets) {
        if (isKnown(t)) continue
        const layout = pageLayout.get(t.surface.slug) || overlayLayout.get(t.surface.slug)
        canvasAdd.push({
            slug: t.surface.slug,
            args: {
                projectId: `projects/${projectId}`,
                sourceUri: t.sourceUri,
                sourceType: 'SCREEN',
                deviceType: layout.deviceType,
                title: t.surface.title || t.surface.slug,
                x: layout.x,
                y: layout.y,
                width: layout.width,
                height: layout.height,
                requestId: `stitch-sync-${projectId}-${t.surface.slug}`,
            },
        })
    }

    const planFile = path.join(cacheDir, 'push-plan.json')
    const plan = {
        generatedAt: new Date().toISOString(),
        projectId,
        missingShots,
        conflicts,
        fileSaveBatches,
        canvasAdd,
        canvasResize: canvasResizes,
        designSystem: designPlan,
    }
    fs.writeFileSync(planFile, JSON.stringify(plan, null, 2) + '\n')

    console.log(`已生成推送计划：${planFile}`)
    console.log(
        `  待上传：${preparedTargets.length} 项（${fileSaveBatches.length} 批），新建节点：${canvasAdd.length}，调整尺寸：${canvasResizes.length}，缺失快照：${missingShots.length}，冲突：${conflicts.length}`,
    )
    if (conflicts.length) {
        for (const c of conflicts) console.error(`  CONFLICT ${c.slug}: ${c.reason}`)
        process.exit(2)
    }
    console.log('下一步：由 Agent 通过 stitch__file_save / stitch__canvas_add / stitch__canvas_resize 执行后，用 --record <result.json> 写回基线')
    process.exit(0)
}

// ---------- Mode 3: 直连 HTTP MCP 执行 ----------
if (conflicts.length && !force) {
    for (const c of conflicts) console.error(`CONFLICT ${c.slug}: ${c.reason}`)
    console.error(`检测到 ${conflicts.length} 项冲突，已中止覆写。先运行 sync-pull.mjs diff 或加 --force。`)
    process.exit(2)
}

const savedByPath = new Map()
const addedByUri = new Map()
const resizedByNodeId = new Map()

for (const [i, t] of preparedTargets.entries()) {
    const fileEntry = {
        path: t.sourceUri,
        content: t.html,
        mimeType: 'text/html',
        ...(!force && t.oldEntry?.file?.etag ? { etag: strongEtag(t.oldEntry.file.etag) } : {}),
    }
    const saved = await client.call('file_save', {
        projectId: `projects/${projectId}`,
        files: [fileEntry],
    })
    const entry = saved.fileEntries?.[0] || {}
    savedByPath.set(t.sourceUri, {
        path: t.sourceUri,
        etag: cleanEtag(entry.etag),
        bytes: Number(entry.contentSizeBytes ?? t.bytes),
        sha256: t.sha256,
    })

    const reused = remoteNodeByUri.get(`SCREEN:${t.sourceUri}`)
    let nodeId = t.oldEntry?.canvasNodeId || reused?.name?.split('/').pop() || null
    if (!nodeId) {
        const layout = pageLayout.get(t.surface.slug) || overlayLayout.get(t.surface.slug)
        const added = await client.call('canvas_add', {
            projectId: `projects/${projectId}`,
            sourceUri: t.sourceUri,
            sourceType: 'SCREEN',
            deviceType: layout.deviceType,
            title: t.surface.title || t.surface.slug,
            x: layout.x,
            y: layout.y,
            width: layout.width,
            height: layout.height,
            requestId: `stitch-sync-${projectId}-${t.surface.slug}`,
        })
        nodeId = added.name?.split('/').pop() || added.canvasNodeId || added.id
        addedByUri.set(t.sourceUri, {
            canvasNodeId: nodeId,
            canvas: { x: layout.x, y: layout.y, width: layout.width, height: layout.height },
        })
    }
    console.log(
        `[${i + 1}/${preparedTargets.length}] ${t.surface.slug} ${(t.bytes / 1024).toFixed(0)}KB etag=${cleanEtag(entry.etag)?.slice(0, 10) || 'n/a'} node=${nodeId}`,
    )
}

for (const r of canvasResizes) {
    if (client.tools.has('canvas_resize')) {
        await client.call('canvas_resize', r.args)
        resizedByNodeId.set(r.args.nodeId, { width: r.args.width, height: r.args.height })
        console.log(`   ↺ canvas_resize ${r.slug} -> ${r.args.width}x${r.args.height}`)
    }
}

let designResult = null
if (designPlan) {
    const content = fs.readFileSync(designFile, 'utf8')
    const saved = await client.call('file_save', {
        projectId: `projects/${projectId}`,
        files: [{ ...designPlan.fileSave.files[0], content }],
    })
    const entry = saved.fileEntries?.[0] || {}
    let dsNodeId = old.designSystem?.canvasNodeId || null
    if (!dsNodeId && designPlan.canvasAdd) {
        const added = await client.call('canvas_add', designPlan.canvasAdd)
        dsNodeId = added.name?.split('/').pop() || added.canvasNodeId || added.id
    }
    designResult = {
        sourceFile: designPlan.sourceFile,
        sourceUri: designPlan.sourceUri,
        bytes: designPlan.bytes,
        ...(entry.etag ? { etag: cleanEtag(entry.etag) } : {}),
        ...(dsNodeId ? { canvasNodeId: dsNodeId } : {}),
    }
    console.log(`已同步设计系统文件（${designResult.bytes} 字节）`)
}

const meta = buildUpdatedMetadata({ savedByPath, addedByUri, resizedByNodeId, designResult })
fs.writeFileSync(metadataFile, JSON.stringify(meta, null, 2) + '\n')
console.log(`完成：${meta.screens.length} 个页面、${meta.overlays.length} 个局部界面`)
