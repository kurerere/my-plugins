// 反向同步与评论/状态检查工具：
//   status   对比 Stitch 远端 etag、本地基线与本地快照，识别 in-sync / local-ahead / remote-ahead / conflict / remote-new / local-new
//   diff     对变更或新增界面执行结构化 HTML/CSS/Token Diff，生成精简 Markdown 报告（.stitch/cache/diff-<slug>.md）
//   comments 拉取未解决评论线程，通过 canvasNodeId 映射到本地 slug / route / localComponent
//   ack      代码修改并验证后，刷新 metadata.json 中的 etag 与基线快照缓存
//
// 支持双通道：传入 --remote-files / --remote-comments（原生 stitch__* 工具输出 JSON），或设置 STITCH_MCP_URL 直连。
import fs from 'node:fs'
import path from 'node:path'

import {
    indexMetadata,
    loadConfig,
    normalizeHtmlForHash,
    prepareHtmlForStitch,
    sourceUriOf,
} from './lib/config.mjs'
import { describeNewScreen, diffSnapshots } from './lib/html-diff.mjs'
import { createMcpClient } from './lib/mcp-client.mjs'

const {
    root,
    config,
    surfacesFile,
    metadataFile,
    snapshotsDir,
    cacheDir,
    designFile,
    mcpUrl,
} = loadConfig()

const args = process.argv.slice(2)
const cmd = args[0]
if (!cmd || cmd.startsWith('--') || !['status', 'diff', 'comments', 'ack'].includes(cmd)) {
    console.error('用法：node sync-pull.mjs <status|diff|comments|ack> [参数]')
    process.exit(1)
}

const rest = args.slice(1)
const hasFlag = (f) => rest.includes(f)
const getArg = (f) => {
    const i = rest.indexOf(f)
    return i >= 0 ? rest[i + 1] : undefined
}
const jsonOut = hasFlag('--json')
const cleanEtag = (e) => (e ? String(e).replaceAll('"', '') : undefined)

const valueFlags = new Set([
    '--remote-files',
    '--remote-dir',
    '--remote-comments',
    '--etag',
    '--remote-html',
    '--from-remote-files',
])
const positional = rest.filter((a, i) => !a.startsWith('--') && !(i > 0 && valueFlags.has(rest[i - 1])))

const surfaces = fs.existsSync(surfacesFile)
    ? JSON.parse(fs.readFileSync(surfacesFile, 'utf8'))
    : []
const metadata = fs.existsSync(metadataFile)
    ? JSON.parse(fs.readFileSync(metadataFile, 'utf8'))
    : { projectId: config.projectId, screens: [], overlays: [] }
const projectId = String(config.projectId || metadata.projectId || '').replace(/^projects\//, '')

const { bySlug, byNodeId, bySourceUri } = indexMetadata(metadata)
const baselinesDir = path.join(cacheDir, 'baselines')
const remoteDirCache = path.join(cacheDir, 'remote')
fs.mkdirSync(baselinesDir, { recursive: true })
fs.mkdirSync(remoteDirCache, { recursive: true })

function parseFileEntries(raw) {
    const list = Array.isArray(raw)
        ? raw
        : raw?.entries || raw?.files || raw?.fileEntries || []
    const map = new Map()
    for (const item of list) {
        if (item?.isDirectory) continue
        const p = item?.path || item?.sourceUri
        if (!p) continue
        map.set(p, {
            path: p,
            etag: cleanEtag(item.etag),
            bytes: Number(item.contentSizeBytes ?? item.sizeBytes ?? item.bytes ?? (item.content ? Buffer.byteLength(item.content, 'utf8') : 0)),
            content: item.content,
        })
    }
    return map
}

async function fetchRemoteFileList(client) {
    const all = []
    let pageToken
    do {
        const res = await client.call('file_list', {
            projectId: `projects/${projectId}`,
            pageSize: 200,
            ...(pageToken ? { pageToken } : {}),
        })
        all.push(...(res.entries || res.files || res.fileEntries || []))
        pageToken = res.nextPageToken
    } while (pageToken)
    return parseFileEntries(all)
}

function getLocalSnapshotSha(slug) {
    const shotPath = path.join(snapshotsDir, `${slug}.html`)
    if (!fs.existsSync(shotPath)) return null
    const prepared = prepareHtmlForStitch(fs.readFileSync(shotPath, 'utf8'), config)
    return normalizeHtmlForHash(prepared).sha256
}

function getBaselineSha(slug, metaEntry) {
    if (metaEntry?.file?.sha256) return metaEntry.file.sha256
    const baselinePath = path.join(baselinesDir, `${slug}.html`)
    if (fs.existsSync(baselinePath)) {
        return normalizeHtmlForHash(fs.readFileSync(baselinePath, 'utf8')).sha256
    }
    return null
}

function readBaselineHtml(slug) {
    const baselinePath = path.join(baselinesDir, `${slug}.html`)
    if (fs.existsSync(baselinePath)) return fs.readFileSync(baselinePath, 'utf8')
    const shotPath = path.join(snapshotsDir, `${slug}.html`)
    if (fs.existsSync(shotPath)) return prepareHtmlForStitch(fs.readFileSync(shotPath, 'utf8'), config)
    return null
}

function writeBaselineHtml(slug, html) {
    const { normalized, sha256 } = normalizeHtmlForHash(html)
    fs.writeFileSync(path.join(baselinesDir, `${slug}.html`), normalized, 'utf8')
    return { sha256, bytes: Buffer.byteLength(html, 'utf8') }
}

// ==================== subcommand: status ====================
if (cmd === 'status') {
    const remoteFilesArg = getArg('--remote-files')
    let remoteMap
    if (remoteFilesArg) {
        remoteMap = parseFileEntries(JSON.parse(fs.readFileSync(path.resolve(remoteFilesArg), 'utf8')))
    } else if (mcpUrl) {
        const client = createMcpClient(mcpUrl)
        await client.connect()
        remoteMap = await fetchRemoteFileList(client)
    } else {
        console.error('缺少远端文件清单：请传入 --remote-files <file_list.json> 或配置环境变量 STITCH_MCP_URL')
        process.exit(1)
    }

    const items = []
    const trackedUris = new Set()

    for (const s of surfaces) {
        const uri = sourceUriOf(s, config)
        trackedUris.add(uri)
        const metaEntry = bySlug.get(s.slug) || bySourceUri.get(uri)
        const remote = remoteMap.get(uri)

        const baselineEtag = cleanEtag(metaEntry?.file?.etag)
        const remoteEtag = remote?.etag
        const localSha = getLocalSnapshotSha(s.slug)
        const baselineSha = getBaselineSha(s.slug, metaEntry)

        const localChanged = Boolean(localSha && baselineSha && localSha !== baselineSha)
        const remoteChanged = Boolean(remoteEtag && baselineEtag && remoteEtag !== baselineEtag)

        let state
        if (baselineEtag) {
            if (!remote) state = 'remote-missing'
            else if (localChanged && remoteChanged) state = 'conflict'
            else if (localChanged) state = 'local-ahead'
            else if (remoteChanged) state = 'remote-ahead'
            else state = 'in-sync'
        } else {
            if (remote && localSha) state = 'conflict'
            else if (remote) state = 'remote-new'
            else if (localSha) state = 'local-new'
            else state = 'untracked'
        }

        items.push({
            slug: s.slug,
            category: s.category,
            sourceUri: uri,
            localComponent: s.localComponent || metaEntry?.localComponent || '',
            canvasNodeId: metaEntry?.canvasNodeId || '',
            state,
            baselineEtag: baselineEtag || null,
            remoteEtag: remoteEtag || null,
        })
    }

    // 检查远端存在但不在 surfaces.json 的界面文件
    const designRel = designFile ? path.relative(root, designFile).split(path.sep).join('/') : null
    for (const [uri, remote] of remoteMap.entries()) {
        if (trackedUris.has(uri)) continue
        if (designRel && uri === designRel) continue
        if (!uri.endsWith('.html')) continue
        const slugMatch = uri.match(/screens\/([^/]+)\/index\.html$/)
        const slug = slugMatch ? slugMatch[1] : path.basename(uri, '.html')
        items.push({
            slug,
            category: 'unknown',
            sourceUri: uri,
            localComponent: '',
            canvasNodeId: bySourceUri.get(uri)?.canvasNodeId || '',
            state: 'remote-new',
            baselineEtag: null,
            remoteEtag: remote.etag || null,
        })
    }

    let designStatus = null
    if (designRel) {
        const remoteDs = remoteMap.get(designRel)
        const baseDs = metadata.designSystem || {}
        const localDsSha = fs.existsSync(designFile)
            ? normalizeHtmlForHash(fs.readFileSync(designFile, 'utf8')).sha256
            : null
        const localChanged = Boolean(localDsSha && baseDs.sha256 && localDsSha !== baseDs.sha256)
        const remoteChanged = Boolean(remoteDs?.etag && baseDs.etag && remoteDs.etag !== cleanEtag(baseDs.etag))
        let state = 'in-sync'
        if (!baseDs.etag) {
            if (remoteDs && localDsSha) state = 'conflict'
            else if (remoteDs) state = 'remote-new'
            else if (localDsSha) state = 'local-new'
            else state = 'untracked'
        } else if (!remoteDs) state = 'remote-missing'
        else if (localChanged && remoteChanged) state = 'conflict'
        else if (localChanged) state = 'local-ahead'
        else if (remoteChanged) state = 'remote-ahead'

        designStatus = {
            sourceUri: designRel,
            state,
            baselineEtag: cleanEtag(baseDs.etag) || null,
            remoteEtag: remoteDs?.etag || null,
        }
    }

    const summary = {}
    for (const it of items) summary[it.state] = (summary[it.state] || 0) + 1
    const pathsToFetch = items
        .filter((it) => ['remote-ahead', 'conflict', 'remote-new'].includes(it.state))
        .map((it) => it.sourceUri)
    if (designStatus && ['remote-ahead', 'conflict', 'remote-new'].includes(designStatus.state)) {
        pathsToFetch.push(designStatus.sourceUri)
    }

    if (jsonOut) {
        console.log(JSON.stringify({ projectId, summary, items, designSystem: designStatus, pathsToFetch }, null, 2))
    } else {
        console.log(`同步状态检查 (projectId=${projectId}):`)
        for (const it of items) {
            const comp = it.localComponent ? ` -> ${it.localComponent}` : ''
            console.log(`  [${it.state.padEnd(12)}] ${it.slug} (${it.sourceUri})${comp}`)
        }
        if (designStatus) {
            console.log(`  [${designStatus.state.padEnd(12)}] DESIGN_SYSTEM (${designStatus.sourceUri})`)
        }
        if (pathsToFetch.length) {
            console.log(`\n建议拉取 paths (${pathsToFetch.length}): ${JSON.stringify(pathsToFetch)}`)
        }
    }
    process.exit(0)
}

// ==================== subcommand: diff ====================
if (cmd === 'diff') {
    const remoteFilesArg = getArg('--remote-files')
    const remoteDirArg = getArg('--remote-dir')
    const remoteMap = new Map()

    if (remoteFilesArg) {
        const parsed = parseFileEntries(JSON.parse(fs.readFileSync(path.resolve(remoteFilesArg), 'utf8')))
        for (const [k, v] of parsed.entries()) remoteMap.set(k, v)
    } else if (remoteDirArg) {
        const dir = path.resolve(remoteDirArg)
        for (const s of surfaces) {
            const bySlugFile = path.join(dir, `${s.slug}.html`)
            const uri = sourceUriOf(s, config)
            const byUriFile = path.join(dir, uri)
            const chosen = fs.existsSync(bySlugFile) ? bySlugFile : fs.existsSync(byUriFile) ? byUriFile : null
            if (chosen) {
                remoteMap.set(uri, { path: uri, content: fs.readFileSync(chosen, 'utf8') })
            }
        }
    } else if (mcpUrl) {
        const client = createMcpClient(mcpUrl)
        await client.connect()
        const fileList = await fetchRemoteFileList(client)
        const targetPaths = []
        for (const s of surfaces) {
            if (positional.length && !positional.includes(s.slug)) continue
            const uri = sourceUriOf(s, config)
            if (fileList.has(uri)) targetPaths.push(uri)
        }
        for (let i = 0; i < targetPaths.length; i += 20) {
            const chunk = targetPaths.slice(i, i + 20)
            const res = await client.call('file_get', { projectId: `projects/${projectId}`, paths: chunk })
            for (const entry of res.fileEntries || []) {
                remoteMap.set(entry.path, {
                    path: entry.path,
                    etag: cleanEtag(entry.etag),
                    content: entry.content,
                })
            }
        }
    } else {
        console.error('缺少远端文件内容：请传入 --remote-files <file_get.json>、--remote-dir <dir> 或配置 STITCH_MCP_URL')
        process.exit(1)
    }

    const results = []
    const seenUris = new Set()
    const surfaceList = surfaces.filter((s) => !positional.length || positional.includes(s.slug))

    const processItem = (slug, uri, metaObj) => {
        const remote = remoteMap.get(uri)
        if (!remote || typeof remote.content !== 'string') return
        seenUris.add(uri)
        fs.writeFileSync(path.join(remoteDirCache, `${slug}.html`), remote.content, 'utf8')
        const baseHtml = readBaselineHtml(slug)
        const diffOutFile = path.join(cacheDir, `diff-${slug}.md`)
        if (baseHtml) {
            const res = diffSnapshots(baseHtml, remote.content, {
                slug,
                sourceUri: uri,
                route: metaObj.route,
                localComponent: metaObj.localComponent,
                canvasNodeId: metaObj.canvasNodeId,
                remoteEtag: remote.etag,
            })
            fs.writeFileSync(diffOutFile, res.markdown + '\n', 'utf8')
            results.push({ slug, sourceUri: uri, kind: 'diff', changed: res.changed, reportFile: diffOutFile, ...res.stats })
        } else {
            const res = describeNewScreen(remote.content, {
                slug,
                sourceUri: uri,
                remoteEtag: remote.etag,
            })
            fs.writeFileSync(diffOutFile, res.markdown + '\n', 'utf8')
            results.push({ slug, sourceUri: uri, kind: 'new-screen', changed: true, reportFile: diffOutFile })
        }
    }

    for (const s of surfaceList) {
        const uri = sourceUriOf(s, config)
        const metaEntry = bySlug.get(s.slug) || bySourceUri.get(uri)
        processItem(s.slug, uri, {
            route: s.route,
            localComponent: s.localComponent || metaEntry?.localComponent || '',
            canvasNodeId: metaEntry?.canvasNodeId || '',
        })
    }
    if (!positional.length) {
        for (const [uri, remote] of remoteMap.entries()) {
            if (seenUris.has(uri) || !uri.endsWith('.html')) continue
            const slugMatch = uri.match(/screens\/([^/]+)\/index\.html$/)
            const slug = slugMatch ? slugMatch[1] : path.basename(uri, '.html')
            processItem(slug, uri, { route: '', localComponent: '', canvasNodeId: '' })
        }
    }

    if (jsonOut) {
        console.log(JSON.stringify({ count: results.length, results }, null, 2))
    } else if (!results.length) {
        console.log('未匹配到需要生成 Diff 的远端文件。')
    } else {
        for (const r of results) {
            console.log(`  [${r.kind}] ${r.slug} changed=${r.changed} -> ${r.reportFile}`)
        }
    }
    process.exit(0)
}

// ==================== subcommand: comments ====================
if (cmd === 'comments') {
    const remoteCommentsArg = getArg('--remote-comments')
    const includeAll = hasFlag('--all')
    let threads = []

    if (remoteCommentsArg) {
        const raw = JSON.parse(fs.readFileSync(path.resolve(remoteCommentsArg), 'utf8'))
        threads = Array.isArray(raw) ? raw : raw.commentThreads || raw.threads || []
    } else if (mcpUrl) {
        const client = createMcpClient(mcpUrl)
        await client.connect()
        let pageToken
        do {
            const res = await client.call('comment_list_threads', {
                projectId: `projects/${projectId}`,
                filter: includeAll ? 'ALL' : 'ACTIVE',
                pageSize: 100,
                ...(pageToken ? { pageToken } : {}),
            })
            threads.push(...(res.commentThreads || res.threads || []))
            pageToken = res.nextPageToken
        } while (pageToken)
    } else {
        console.error('缺少评论线程数据：请传入 --remote-comments <threads.json> 或配置 STITCH_MCP_URL')
        process.exit(1)
    }

    const mapped = []
    for (const t of threads) {
        const state = t.state || (t.resolved ? 'RESOLVED' : 'ACTIVE')
        if (!includeAll && state === 'RESOLVED') continue
        const threadId = t.threadId || t.id || (t.name ? String(t.name).split('/').pop() : '')
        const rawAnchor = t.anchorId || t.anchor?.nodeId || ''
        const anchorId = String(rawAnchor).split('/').pop()
        let entry = anchorId ? byNodeId.get(anchorId) : null
        let isDesignSystem = false
        if (!entry && anchorId && metadata.designSystem?.canvasNodeId === anchorId) {
            isDesignSystem = true
        }
        const surfaceMatch = entry ? surfaces.find((s) => s.slug === entry.slug) : null
        const rootComment = t.rootComment || t.comments?.[0] || {}
        const replies = (t.replies || t.comments?.slice(1) || []).map((r) => ({
            author: r.author?.displayName || r.author || '',
            text: r.text || r.content || '',
            createTime: r.createTime || '',
        }))
        mapped.push({
            threadId,
            anchorId,
            state,
            slug: isDesignSystem ? 'DESIGN_SYSTEM' : entry?.slug || '',
            title: isDesignSystem ? 'Design System' : surfaceMatch?.title || entry?.title || entry?.label || '',
            route: surfaceMatch?.route ?? entry?.route ?? '',
            localComponent: surfaceMatch?.localComponent || entry?.localComponent || '',
            sourceUri: isDesignSystem ? metadata.designSystem?.sourceUri : entry?.sourceUri || '',
            author: rootComment.author?.displayName || rootComment.author || t.author || '',
            text: rootComment.text || rootComment.content || t.text || '',
            replies,
        })
    }

    const mdLines = [`# Stitch 活跃评审评论 (${mapped.length} 条)`, '']
    for (const item of mapped) {
        mdLines.push(`## Thread \`${item.threadId}\` [${item.state}]`)
        mdLines.push(`- **anchorId**: \`${item.anchorId || 'unanchored'}\``)
        if (item.slug) mdLines.push(`- **surface**: \`${item.slug}\` (${item.title})`)
        if (item.localComponent) mdLines.push(`- **localComponent**: \`${item.localComponent}\``)
        if (item.route !== '') mdLines.push(`- **route**: \`${item.route}\``)
        if (item.sourceUri) mdLines.push(`- **sourceUri**: \`${item.sourceUri}\``)
        mdLines.push(`- **评论 (${item.author || 'Reviewer'})**: ${item.text}`)
        for (const r of item.replies) {
            mdLines.push(`  - 回复 (${r.author || 'User'}): ${r.text}`)
        }
        mdLines.push('')
    }

    const outMd = path.join(cacheDir, 'comments.md')
    fs.writeFileSync(outMd, mdLines.join('\n'), 'utf8')
    if (jsonOut) {
        console.log(JSON.stringify({ count: mapped.length, reportFile: outMd, threads: mapped }, null, 2))
    } else {
        console.log(`已映射 ${mapped.length} 条评论 -> ${outMd}`)
        for (const item of mapped) {
            console.log(`  - [${item.threadId}] ${item.slug || item.anchorId} (${item.localComponent || '未映射组件'}): ${item.text.slice(0, 60)}`)
        }
    }
    process.exit(0)
}

// ==================== subcommand: ack ====================
if (cmd === 'ack') {
    const etagArg = cleanEtag(getArg('--etag'))
    const remoteHtmlArg = getArg('--remote-html')
    const fromRemoteArg = getArg('--from-remote-files')
    const ackDesign = hasFlag('--design')

    const screens = Array.isArray(metadata.screens) ? [...metadata.screens] : []
    const overlays = Array.isArray(metadata.overlays) ? [...metadata.overlays] : []

    const upsertMeta = (slug, uri, info) => {
        const s = surfaces.find((x) => x.slug === slug)
        const isPage = s ? s.category === 'page' : !overlays.some((o) => o.slug === slug)
        const list = isPage ? screens : overlays
        const idx = list.findIndex((x) => x.slug === slug)
        const prev = idx >= 0 ? list[idx] : {}
        const updated = {
            ...prev,
            slug,
            ...(isPage
                ? { label: prev.label || `/${String(s?.route || '').replace(/^\/+/, '')}`, routeKey: prev.routeKey || slug }
                : { title: s?.title || prev.title || slug, category: s?.category || prev.category || 'panel', route: s?.route ?? prev.route ?? '' }),
            sourceUri: uri,
            ...(s?.localComponent || prev.localComponent ? { localComponent: s?.localComponent || prev.localComponent } : {}),
            file: {
                ...(prev.file || {}),
                ...(info.bytes !== undefined ? { bytes: info.bytes } : {}),
                ...(info.etag ? { etag: info.etag } : {}),
                ...(info.sha256 ? { sha256: info.sha256 } : {}),
            },
        }
        if (idx >= 0) list[idx] = updated
        else list.push(updated)
    }

    let ackCount = 0
    if (fromRemoteArg) {
        const remoteMap = parseFileEntries(JSON.parse(fs.readFileSync(path.resolve(fromRemoteArg), 'utf8')))
        const designRel = designFile ? path.relative(root, designFile).split(path.sep).join('/') : null
        for (const s of surfaces) {
            if (positional.length && !positional.includes(s.slug)) continue
            const uri = sourceUriOf(s, config)
            const entry = remoteMap.get(uri)
            if (!entry) continue
            let sha256
            let bytes = entry.bytes
            if (typeof entry.content === 'string') {
                const res = writeBaselineHtml(s.slug, entry.content)
                sha256 = res.sha256
                bytes = res.bytes
            }
            upsertMeta(s.slug, uri, { etag: entry.etag, bytes, sha256 })
            ackCount++
        }
        if (designRel && remoteMap.has(designRel)) {
            const ds = remoteMap.get(designRel)
            const sha256 = typeof ds.content === 'string' ? normalizeHtmlForHash(ds.content).sha256 : metadata.designSystem?.sha256
            metadata.designSystem = {
                ...(metadata.designSystem || {}),
                sourceFile: path.basename(designFile),
                sourceUri: designRel,
                bytes: ds.bytes || metadata.designSystem?.bytes || 0,
                ...(ds.etag ? { etag: ds.etag } : {}),
                ...(sha256 ? { sha256 } : {}),
            }
            ackCount++
        }
    } else {
        if (ackDesign && designFile && fs.existsSync(designFile)) {
            const content = fs.readFileSync(designFile, 'utf8')
            const designRel = path.relative(root, designFile).split(path.sep).join('/')
            metadata.designSystem = {
                ...(metadata.designSystem || {}),
                sourceFile: path.basename(designFile),
                sourceUri: designRel,
                bytes: Buffer.byteLength(content, 'utf8'),
                sha256: normalizeHtmlForHash(content).sha256,
                ...(etagArg ? { etag: etagArg } : {}),
            }
            ackCount++
        }
        for (const slug of positional) {
            const s = surfaces.find((x) => x.slug === slug)
            const prev = bySlug.get(slug)
            const uri = s ? sourceUriOf(s, config) : prev?.sourceUri || `screens/${slug}/index.html`
            let htmlPath = remoteHtmlArg ? path.resolve(remoteHtmlArg) : path.join(remoteDirCache, `${slug}.html`)
            if (!fs.existsSync(htmlPath)) {
                const shotPath = path.join(snapshotsDir, `${slug}.html`)
                if (fs.existsSync(shotPath)) htmlPath = shotPath
            }
            let sha256
            let bytes
            if (fs.existsSync(htmlPath)) {
                const res = writeBaselineHtml(slug, fs.readFileSync(htmlPath, 'utf8'))
                sha256 = res.sha256
                bytes = res.bytes
            }
            upsertMeta(slug, uri, { etag: etagArg, bytes, sha256 })
            ackCount++
        }
    }

    if (!ackCount) {
        console.error('未更新任何条目：请指定 <slug...> --etag <etag> 或 --from-remote-files <json>')
        process.exit(1)
    }

    metadata.screens = screens
    metadata.overlays = overlays
    metadata.lastSyncTime = new Date().toISOString()
    fs.writeFileSync(metadataFile, JSON.stringify(metadata, null, 2) + '\n')
    console.log(`已确认同步基线 (${ackCount} 项) -> ${metadataFile}`)
}
