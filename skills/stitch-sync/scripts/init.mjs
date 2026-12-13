// 初始化项目的 Stitch 同步数据：统一放在仓库根 .stitch/ 下（Stitch 官方约定）。
// 用法：node <skill-dir>/scripts/init.mjs --project-id <id> [选项]
//   --dev-server <url>        前端开发地址；不传时按 package.json 探测
//   --api-server <url>        后端地址；默认与 dev-server 相同
//   --route-mode <mode>       路由模式：history（默认）或 hash
//   --device-type <type>      设备类型：DESKTOP（默认）、MOBILE 或 TABLET
//   --deps-root <dir>         安装 puppeteer 的目录；不传时自动探测
//   --design-file <path>      设计系统文件；不传时探测 .stitch/DESIGN.md 或 DESIGN.md
//   --auth-mode <mode>        认证模式：none | cookie | bearer | storage
//   --auth-url <url>          项目登录接口；提供后代理可自动登录
//   --force                   覆盖已有 config.json
// Stitch MCP 与其凭证由宿主负责，本脚本不写入任何 MCP 配置。
import fs from 'node:fs'
import net from 'node:net'
import path from 'node:path'

import { findDepsRoot, STITCH_DIR } from './lib/config.mjs'

const args = process.argv.slice(2)
const arg = (name) => {
    const i = args.indexOf(name)
    return i >= 0 ? args[i + 1] : undefined
}
const has = (name) => args.includes(name)

const root = process.cwd()
const dir = path.join(root, STITCH_DIR)
const configFile = path.join(dir, 'config.json')

if (fs.existsSync(configFile) && !has('--force')) {
    console.error(`已存在配置：${configFile}\n需要重建时加 --force`)
    process.exit(1)
}

function readPackage() {
    const file = path.join(root, 'package.json')
    if (!fs.existsSync(file)) return {}
    try {
        return JSON.parse(fs.readFileSync(file, 'utf8'))
    } catch {
        return {}
    }
}

function detectDevServer(pkg) {
    const scripts = Object.values(pkg.scripts || {}).join(' ')
    const explicit = scripts.match(/(?:--port|-p)\s+(\d+)/)
    if (explicit) return `http://127.0.0.1:${explicit[1]}`
    const deps = { ...(pkg.dependencies || {}), ...(pkg.devDependencies || {}) }
    if (deps.vite) return 'http://127.0.0.1:5173'
    if (deps.next || deps.nuxt || deps['react-scripts']) return 'http://127.0.0.1:3000'
    if (deps['@angular/cli']) return 'http://127.0.0.1:4200'
    if (deps.astro) return 'http://127.0.0.1:4321'
    return ''
}

function detectRouteMode() {
    const srcDir = path.join(root, 'src')
    if (!fs.existsSync(srcDir)) return 'history'
    try {
        const files = fs.readdirSync(srcDir, { withFileTypes: true })
        for (const entry of files) {
            if (!entry.isFile() || !/\.(tsx?|jsx?|vue|mjs)$/.test(entry.name)) continue
            const content = fs.readFileSync(path.join(srcDir, entry.name), 'utf8')
            if (/\b(?:createHashRouter|HashRouter|createWebHashHistory)\b/.test(content)) {
                return 'hash'
            }
        }
    } catch {
        // 忽略探测异常，回落到 history
    }
    return 'history'
}

async function freePort(start) {
    for (let port = start; port < start + 200; port++) {
        const ok = await new Promise((resolve) => {
            const server = net.createServer()
            server.once('error', () => resolve(false))
            server.once('listening', () => server.close(() => resolve(true)))
            server.listen(port, '127.0.0.1')
        })
        if (ok) return port
    }
    throw new Error('找不到可用端口')
}

function detectDesignFile() {
    const official = path.join(dir, 'DESIGN.md')
    if (fs.existsSync(official)) return `${STITCH_DIR}/DESIGN.md`
    if (fs.existsSync(path.join(root, 'DESIGN.md'))) return 'DESIGN.md'
    return ''
}

function detectDesignTokens() {
    const candidates = [
        'src/index.css',
        'src/globals.css',
        'src/app/globals.css',
        'app/globals.css',
        'src/styles/tokens.css',
        'src/styles/variables.css',
        'tailwind.config.ts',
        'tailwind.config.js',
        'tailwind.config.mjs',
    ]
    return candidates.filter((rel) => fs.existsSync(path.join(root, rel)))
}

const pkg = readPackage()
const projectId = arg('--project-id') || process.env.STITCH_PROJECT_ID
if (!projectId) {
    console.error('缺少 Stitch 项目 ID：--project-id <id> 或环境变量 STITCH_PROJECT_ID')
    process.exit(1)
}

const devServer = arg('--dev-server') || detectDevServer(pkg)
if (!devServer) {
    console.error('无法探测前端开发地址：用 --dev-server <url> 指定')
    process.exit(1)
}

const routeMode = arg('--route-mode') || detectRouteMode()
if (routeMode !== 'history' && routeMode !== 'hash') {
    console.error(`不支持的 --route-mode：${routeMode}（可选 history | hash）`)
    process.exit(1)
}

const deviceType = String(arg('--device-type') || 'DESKTOP').toUpperCase()
const apiServer = arg('--api-server') || devServer
const depsRoot = arg('--deps-root') || path.relative(root, findDepsRoot(root) || root) || '.'
const designFile = arg('--design-file') ?? detectDesignFile()
const designTokens = detectDesignTokens()
const authUrl = arg('--auth-url') || ''
const authMode = arg('--auth-mode') || (authUrl ? 'cookie' : 'none')

const authPort = await freePort(4310)
const anonPort = await freePort(authPort + 1)

const config = {
    projectId,
    title: arg('--title') || pkg.name || path.basename(root),
    projectType: 'DESIGN_V2',
    deviceType,
    routeMode,
    depsRoot: depsRoot === '' ? '.' : depsRoot,
    devServer,
    apiServer,
    apiPrefixes: ['/api'],
    authPrefixes: ['/auth'],
    proxy: { authPort, anonPort },
    ...(designFile ? { designFile } : {}),
    ...(designTokens.length ? { designTokens } : {}),
}

if (authMode !== 'none' || authUrl) {
    const passKey = 'passwordField'
    config.auth = {
        mode: authMode,
        ...(authUrl ? { url: authUrl, method: 'POST' } : {}),
        ...(authMode === 'cookie' || authMode === 'bearer'
            ? {
                  usernameField: arg('--auth-user-field') || 'username',
                  [passKey]: arg('--auth-pass-field') || 'password',
                  usernameEnv: arg('--auth-user-env') || 'APP_USERNAME',
                  passwordEnv: arg('--auth-pass-env') || 'APP_PASSWORD',
              }
            : {}),
        ...(authMode === 'bearer' ? { tokenPath: 'token', storageKey: '' } : {}),
        ...(authMode === 'storage'
            ? { storage: { localStorage: {}, sessionStorage: {} } }
            : {}),
        language: {
            storageKey: arg('--auth-language-key') || '',
            value: arg('--auth-language-value') || '',
        },
    }
}

fs.mkdirSync(path.join(dir, 'designs'), { recursive: true })
fs.mkdirSync(path.join(dir, 'cache'), { recursive: true })
fs.writeFileSync(configFile, JSON.stringify(config, null, 2) + '\n')

const surfacesFile = path.join(dir, 'surfaces.json')
if (!fs.existsSync(surfacesFile)) {
    const starter = [
        {
            slug: 'home',
            title: '首页',
            category: 'page',
            route: '',
            localComponent: '',
        },
    ]
    fs.writeFileSync(surfacesFile, JSON.stringify(starter, null, 2) + '\n')
}

const metadataFile = path.join(dir, 'metadata.json')
if (!fs.existsSync(metadataFile)) {
    fs.writeFileSync(
        metadataFile,
        JSON.stringify({ projectId, title: config.title, projectType: 'DESIGN_V2', deviceType, screens: [], overlays: [] }, null, 2) + '\n',
    )
}

const readmeFile = path.join(dir, 'README.md')
if (!fs.existsSync(readmeFile)) {
    fs.writeFileSync(
        readmeFile,
        `# Stitch 同步数据

- \`config.json\`：项目配置（地址、路由模式、认证方式、Token 文件、依赖根），含凭据引用，不入库
- \`surfaces.json\`：界面清单与 \`localComponent\` 源码映射
- \`metadata.json\`：Stitch 项目与界面标识、\`canvasNodeId\`、\`etag\` 基线
- \`designs/\`：本地快照缓存，不入库
- \`cache/\`：中间推送计划、基线与 Diff 报告缓存，不入库
- \`DESIGN.md\`：设计系统文件（如项目采用）
`,
    )
}

const ignoreFile = path.join(root, '.gitignore')
const ignores = [`${STITCH_DIR}/config.json`, `${STITCH_DIR}/designs/`, `${STITCH_DIR}/cache/`]
const current = fs.existsSync(ignoreFile) ? fs.readFileSync(ignoreFile, 'utf8') : ''
const missing = ignores.filter((line) => !current.split(/\r?\n/).includes(line))
if (missing.length) {
    const prefix = current && !current.endsWith('\n') ? '\n' : ''
    fs.appendFileSync(ignoreFile, `${prefix}${missing.join('\n')}\n`)
}

console.log(`已初始化 ${dir}`)
console.log(`  配置：${configFile}（routeMode=${routeMode}, deviceType=${deviceType}, auth=${authMode}）`)
console.log(`  界面清单：${surfacesFile}`)
console.log(`  依赖根：${path.resolve(root, config.depsRoot)}`)
if (designTokens.length) console.log(`  探测到 Token 文件：${designTokens.join(', ')}`)
if (authMode === 'none') console.log('  提示：当前 auth.mode=none，代理只透传请求；可按需改为 cookie/bearer/storage')
console.log('  支持双通道：宿主原生 stitch__* 工具（plan+record）或环境变量 STITCH_MCP_URL')
