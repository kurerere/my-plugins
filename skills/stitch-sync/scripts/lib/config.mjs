// 项目配置加载与共享工具函数。所有项目级数据统一放在仓库根的 .stitch/ 目录。
// 技能本身不携带业务默认值；项目地址、端口、认证方式与依赖根由 .stitch/config.json 提供。
import crypto from 'node:crypto'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import path from 'node:path'

export const STITCH_DIR = '.stitch'

export const DEFAULTS = {
    deviceType: 'DESKTOP',
    routeMode: 'history',
    paths: {
        surfaces: '.stitch/surfaces.json',
        metadata: '.stitch/metadata.json',
        snapshots: '.stitch/designs',
        cache: '.stitch/cache',
    },
    apiPrefixes: ['/api'],
    authPrefixes: ['/auth'],
    designTokens: [],
    fonts: {
        googleFontsUrl: '',
    },
    snapshot: {
        wait: 2500,
        timeout: 45000,
        minBytes: 10000,
        inlineCanvas: true,
    },
    canvas: {
        columns: [0, 1560, 3120, 4680],
        defaultWidth: 1440,
        defaultHeight: 900,
        mobileViewport: '390x844',
        mobileWidth: 390,
        tabletViewport: '768x1024',
        tabletWidth: 768,
        pageGap: 160,
        topGap: 400,
        resizeThreshold: 40,
        overlayOrder: ['tab', 'panel', 'dialog', 'state'],
    },
    // Stitch 官方文件布局：每个界面保存为 screens/<slug>/index.html。
    sourceUri: 'screens/{slug}/index.html',
}

const REQUIRED = ['projectId', 'devServer', 'depsRoot']

function merge(base, override) {
    if (!override || typeof override !== 'object' || Array.isArray(override)) return override ?? base
    const out = { ...base }
    for (const [key, value] of Object.entries(override)) {
        out[key] =
            value && typeof value === 'object' && !Array.isArray(value)
                ? merge(base?.[key] ?? {}, value)
                : value
    }
    return out
}

export function findRoot(startDir = process.cwd()) {
    let dir = path.resolve(startDir)
    while (true) {
        if (fs.existsSync(path.join(dir, STITCH_DIR, 'config.json'))) return dir
        const parent = path.dirname(dir)
        if (parent === dir) return null
        dir = parent
    }
}

export function assertNodeVersion(minMajor = 22, minMinor = 6, rawVersion = process.versions.node) {
    const match = /^v?(\d+)\.(\d+)/.exec(String(rawVersion || ''))
    const major = match ? Number(match[1]) : 0
    const minor = match ? Number(match[2]) : 0
    if (!match || major < minMajor || (major === minMajor && minor < minMinor)) {
        const error = new Error(
            `snapshot.ts 需要 Node >= ${minMajor}.${minMinor}（原生 TypeScript 剥离），当前版本 ${rawVersion}；请升级 Node`,
        )
        error.code = 'UNSUPPORTED_NODE'
        throw error
    }
}

export function loadConfig(startDir = process.cwd()) {
    const root = findRoot(startDir) ?? path.resolve(startDir)
    const configFile = path.join(root, STITCH_DIR, 'config.json')
    if (!fs.existsSync(configFile)) {
        const error = new Error(
            `未找到项目配置：${configFile}\n先运行初始化：node <skill-dir>/scripts/init.mjs --project-id <id>`,
        )
        error.code = 'NO_CONFIG'
        throw error
    }
    const raw = JSON.parse(fs.readFileSync(configFile, 'utf8'))
    const missing = REQUIRED.filter((key) => !raw[key])
    if (missing.length) {
        const error = new Error(`配置文件缺少必填项：${missing.join(', ')}（${configFile}）`)
        error.code = 'INVALID_CONFIG'
        throw error
    }
    const config = merge(DEFAULTS, raw)
    config.auth = normalizeAuth(config.auth)
    const abs = (p) => path.resolve(root, p)
    return {
        root,
        config,
        configFile,
        depsRoot: abs(config.depsRoot),
        surfacesFile: abs(config.paths.surfaces),
        metadataFile: abs(config.paths.metadata),
        snapshotsDir: abs(config.paths.snapshots),
        cacheDir: abs(config.paths.cache),
        designFile: config.designFile ? abs(config.designFile) : null,
        mcpUrl: process.env.STITCH_MCP_URL || '',
    }
}

/** 兼容旧版 auth 配置：缺省 mode 时按是否配置 auth.url 推断为 cookie 或 none。 */
export function normalizeAuth(auth) {
    if (!auth || typeof auth !== 'object') return { mode: 'none' }
    if (auth.mode) return { ...auth }
    if (auth.url) return { ...auth, mode: 'cookie' }
    return { ...auth, mode: 'none' }
}

/** 从项目根目录的 .env 文件读取环境变量（仅作为 process.env 的补充）。 */
export function loadDotEnv(root) {
    const file = path.resolve(root, '.env')
    if (!fs.existsSync(file)) return {}
    return Object.fromEntries(
        fs
            .readFileSync(file, 'utf8')
            .split(/\r?\n/)
            .map((line) => line.match(/^\s*([A-Za-z0-9_]+)\s*=\s*(.*)\s*$/))
            .filter(Boolean)
            .map((m) => [m[1], m[2].trim().replace(/^["']|["']$/g, '')]),
    )
}

/** 根据 surface 与 config 解析抓取 URL，支持显式 url、history 路由与 hash 路由。 */
export function urlOf(surface, config) {
    if (surface.url) return surface.url
    const base = surface.port
        ? `http://127.0.0.1:${surface.port}`
        : String(config.devServer || '').replace(/\/$/, '')
    const mode = surface.routeMode || config.routeMode || 'history'
    const cleanRoute = String(surface.route ?? '')
        .trim()
        .replace(/^#\//, '')
        .replace(/^\/+/, '')
    if (mode === 'hash') {
        return `${base}/#/${cleanRoute}`
    }
    return cleanRoute ? `${base}/${cleanRoute}` : `${base}/`
}

/** 解析 surface 在 Stitch 项目内的存储路径。 */
export function sourceUriOf(surface, config) {
    const template =
        surface.sourceUri ||
        (typeof config.sourceUri === 'string'
            ? config.sourceUri
            : surface.category === 'page'
              ? config.sourceUri?.page || 'screens/{slug}/index.html'
              : config.sourceUri?.overlay || 'screens/{slug}/index.html')
    return template.replace('{slug}', surface.slug)
}

/** 根据 deviceType 与显式配置推导默认页面宽度。 */
export function pageWidthOf(config) {
    if (typeof config.canvas?.pageWidth === 'number' && config.canvas.pageWidth > 0) {
        return config.canvas.pageWidth
    }
    const dev = String(config.deviceType || 'DESKTOP').toUpperCase()
    if (dev === 'MOBILE') return config.canvas.mobileWidth
    if (dev === 'TABLET') return config.canvas.tabletWidth
    return config.canvas.defaultWidth
}

/** 解析 surface 使用的视口字符串（WIDTHxHEIGHT）。 */
export function viewportOf(surface, config) {
    if (surface.viewport) return surface.viewport
    if (surface.category === 'page' && typeof config.canvas?.pageWidth === 'number') {
        return `${config.canvas.pageWidth}x${config.canvas.defaultHeight}`
    }
    const dev = String(surface.deviceType || config.deviceType || 'DESKTOP').toUpperCase()
    if (dev === 'MOBILE') return config.canvas.mobileViewport
    if (dev === 'TABLET') return config.canvas.tabletViewport
    return `${config.canvas.defaultWidth}x${config.canvas.defaultHeight}`
}

/** 解析 surface 在画布上的逻辑宽度。 */
export function widthOf(surface, config) {
    const vp = viewportOf(surface, config)
    const match = String(vp).match(/^(\d+)x(\d+)$/)
    if (match) return Number(match[1])
    return pageWidthOf(config)
}

/** 根据视口宽度判定 Stitch canvas_add 的 deviceType。 */
export function deviceTypeOf(surface, config) {
    if (surface.deviceType) return String(surface.deviceType).toUpperCase()
    const w = widthOf(surface, config)
    if (w <= 500) return 'MOBILE'
    if (w <= 900) return 'TABLET'
    return 'DESKTOP'
}

const FONT_FACE_RE = /@font-face\s*\{[^{}]*\}/gs

/** 剥离本地 @font-face 并按配置注入预览字体外链。 */
export function prepareHtmlForStitch(html, config) {
    let out = String(html).replace(FONT_FACE_RE, '')
    const url = config.fonts?.googleFontsUrl || ''
    if (!url || out.includes(url)) return out
    const link = `    <link rel="stylesheet" href="${url}">\n`
    const anchor = '<style id="extracted-cssom-bundle">'
    if (out.includes(anchor)) return out.replace(anchor, link + anchor)
    if (out.includes('</head>')) return out.replace('</head>', link + '</head>')
    return link + out
}

/** 对快照 HTML 做去噪归一化并计算 SHA-256，用于本地变更检测。 */
export function normalizeHtmlForHash(html) {
    const normalized = String(html)
        .replace(FONT_FACE_RE, '')
        .replace(/<style\b[^>]*>\s*<\/style>/gi, '')
        .replace(/\r\n/g, '\n')
        .replace(/>\s+</g, '><')
        .replace(/[ \t]{2,}/g, ' ')
        .trim()
    const sha256 = crypto.createHash('sha256').update(normalized, 'utf8').digest('hex')
    return { normalized, sha256 }
}

/** 统一索引 metadata.json 中的 screens 与 overlays，避免局部界面漏索引。 */
export function indexMetadata(metadata = {}) {
    const screens = Array.isArray(metadata.screens) ? metadata.screens : []
    const overlays = Array.isArray(metadata.overlays) ? metadata.overlays : []
    const all = [...screens, ...overlays]
    const bySlug = new Map()
    const byNodeId = new Map()
    const bySourceUri = new Map()
    for (const item of all) {
        if (!item) continue
        if (item.slug) bySlug.set(item.slug, item)
        if (item.canvasNodeId) byNodeId.set(item.canvasNodeId, item)
        if (item.sourceUri) bySourceUri.set(item.sourceUri, item)
    }
    return { bySlug, byNodeId, bySourceUri, all }
}

/** 从指定目录解析依赖，使技能脚本可以使用项目安装的 puppeteer 等包。 */
export function projectRequire(root) {
    return createRequire(path.join(root, 'package.json'))
}

/** 在 root、浅层子目录以及 monorepo 常见 workspace 目录中查找依赖所在包目录。 */
export function findDepsRoot(root, dependency = 'puppeteer') {
    const candidates = [root]
    const pushSubdirs = (base) => {
        try {
            for (const entry of fs.readdirSync(base, { withFileTypes: true })) {
                if (!entry.isDirectory() || entry.name.startsWith('.') || entry.name === 'node_modules') continue
                candidates.push(path.join(base, entry.name))
            }
        } catch {
            // 忽略不可读目录
        }
    }
    pushSubdirs(root)
    for (const ws of ['apps', 'packages']) {
        const wsDir = path.join(root, ws)
        if (fs.existsSync(wsDir)) pushSubdirs(wsDir)
    }
    for (const dir of candidates) {
        if (fs.existsSync(path.join(dir, 'node_modules', dependency, 'package.json'))) return dir
    }
    return null
}
