// 项目配置加载。所有项目级数据统一放在仓库根的 .stitch/ 目录（Stitch 官方约定）。
// 这里只保留技能行为参数；项目地址、端口、登录配置、依赖根由 .stitch/config.json 提供。
// Stitch MCP 与凭证由宿主负责，技能只读取宿主注入的 STITCH_MCP_URL。
import fs from 'node:fs'
import { createRequire } from 'node:module'
import path from 'node:path'

export const STITCH_DIR = '.stitch'

// 技能行为参数：画布布局、抓取等待与默认文件路径。可在项目配置里覆盖，但不是项目数据。
export const DEFAULTS = {
    paths: {
        surfaces: '.stitch/surfaces.json',
        metadata: '.stitch/metadata.json',
        snapshots: '.stitch/designs',
    },
    fonts: {
        googleFontsUrl: '',
    },
    snapshot: {
        wait: 3200,
        timeout: 45000,
        minBytes: 50000,
    },
    canvas: {
        columns: [0, 1560, 3120, 4680],
        pageWidth: 390,
        defaultWidth: 1440,
        defaultHeight: 900,
        mobileViewport: '390x844',
        mobileWidth: 390,
        pageGap: 160,
        topGap: 400,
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

export function loadConfig(startDir = process.cwd()) {
    const root = findRoot(startDir) ?? path.resolve(startDir)
    const configFile = path.join(root, STITCH_DIR, 'config.json')
    if (!fs.existsSync(configFile)) {
        const error = new Error(
            `未找到项目配置：${configFile}\n先运行初始化：node <skill-dir>/scripts/init.mjs`,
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
    const abs = (p) => path.resolve(root, p)
    return {
        root,
        config,
        configFile,
        depsRoot: abs(config.depsRoot),
        surfacesFile: abs(config.paths.surfaces),
        metadataFile: abs(config.paths.metadata),
        snapshotsDir: abs(config.paths.snapshots),
        designFile: config.designFile ? abs(config.designFile) : null,
        mcpUrl: process.env.STITCH_MCP_URL || '',
    }
}

/** 从指定目录解析依赖，使技能脚本可以使用项目安装的 puppeteer 等包。 */
export function projectRequire(root) {
    return createRequire(path.join(root, 'package.json'))
}

/** 在 root 及其浅层子包中查找安装了指代依赖的目录。 */
export function findDepsRoot(root, dependency = 'puppeteer') {
    const candidates = [root]
    try {
        for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
            if (!entry.isDirectory() || entry.name.startsWith('.') || entry.name === 'node_modules') continue
            candidates.push(path.join(root, entry.name))
        }
    } catch {
        // 无法读取目录时只检查根
    }
    for (const dir of candidates) {
        if (fs.existsSync(path.join(dir, 'node_modules', dependency, 'package.json'))) return dir
    }
    return null
}
