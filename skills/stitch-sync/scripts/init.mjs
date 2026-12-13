// 初始化项目的 Stitch 同步数据：统一放在仓库根 .stitch/ 下（Stitch 官方约定）。
// 用法：node <skill-dir>/scripts/init.mjs --project-id <id> [选项]
//   --dev-server <url>        前端开发地址；不传时按 package.json 探测
//   --api-server <url>        后端地址；默认与 dev-server 相同
//   --deps-root <dir>         安装 puppeteer 的目录；不传时自动探测
//   --design-file <path>      设计系统文件；不传时探测 .stitch/DESIGN.md 或 DESIGN.md
//   --mcp-url <url>           Stitch MCP 端点；也可用环境变量 STITCH_MCP_URL
//   --auth-url <url>          登录接口；提供后代理可自动登录
//   --force                   覆盖已有 config.json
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
    if (deps.next) return 'http://127.0.0.1:3000'
    if (deps['@angular/cli']) return 'http://127.0.0.1:4200'
    if (deps.astro) return 'http://127.0.0.1:4321'
    return ''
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
const apiServer = arg('--api-server') || devServer
const depsRoot = arg('--deps-root') || path.relative(root, findDepsRoot(root) || root) || '.'
const designFile = arg('--design-file') ?? detectDesignFile()
const mcpUrl = arg('--mcp-url') || process.env.STITCH_MCP_URL || ''
const authUrl = arg('--auth-url') || ''

const authPort = await freePort(4310)
const anonPort = await freePort(authPort + 1)

const config = {
    projectId,
    title: arg('--title') || pkg.name || path.basename(root),
    projectType: 'DESIGN_V2',
    deviceType: arg('--device-type') || 'DESKTOP',
    depsRoot: depsRoot === '' ? '.' : depsRoot,
    devServer,
    apiServer,
    proxy: { authPort, anonPort },
    mcp: { url: mcpUrl },
    ...(designFile ? { designFile } : {}),
}
if (authUrl) {
    const passKey = 'passwordField'
    config.auth = {
        url: authUrl,
        method: 'POST',
        usernameField: arg('--auth-user-field') || 'username',
        [passKey]: arg('--auth-pass-field') || 'password',
        usernameEnv: arg('--auth-user-env') || 'APP_USERNAME',
        passwordEnv: arg('--auth-pass-env') || 'APP_PASSWORD',
        language: {
            storageKey: arg('--auth-language-key') || '',
            value: arg('--auth-language-value') || '',
        },
    }
}

fs.mkdirSync(path.join(dir, 'designs'), { recursive: true })
fs.writeFileSync(configFile, JSON.stringify(config, null, 2) + '\n')

const surfacesFile = path.join(dir, 'surfaces.json')
if (!fs.existsSync(surfacesFile)) fs.writeFileSync(surfacesFile, '[]\n')

const metadataFile = path.join(dir, 'metadata.json')
if (!fs.existsSync(metadataFile)) {
    fs.writeFileSync(
        metadataFile,
        JSON.stringify({ projectId, title: config.title, screens: [], overlays: [] }, null, 2) + '\n',
    )
}

const readmeFile = path.join(dir, 'README.md')
if (!fs.existsSync(readmeFile)) {
    fs.writeFileSync(
        readmeFile,
        `# Stitch 同步数据

- \`config.json\`：项目配置（地址、端口、认证、MCP 端点），含凭据引用，不入库
- \`surfaces.json\`：界面清单，抓取与上传的依据
- \`metadata.json\`：Stitch 项目与界面标识、etag 基线
- \`designs/\`：本地快照缓存，不入库
- \`DESIGN.md\`：设计系统文件（如项目采用）
`,
    )
}

const ignoreFile = path.join(root, '.gitignore')
const ignores = [`${STITCH_DIR}/config.json`, `${STITCH_DIR}/designs/`]
const current = fs.existsSync(ignoreFile) ? fs.readFileSync(ignoreFile, 'utf8') : ''
const missing = ignores.filter((line) => !current.split(/\r?\n/).includes(line))
if (missing.length) {
    const prefix = current && !current.endsWith('\n') ? '\n' : ''
    fs.appendFileSync(ignoreFile, `${prefix}${missing.join('\n')}\n`)
}

console.log(`已初始化 ${dir}`)
console.log(`  配置：${configFile}`)
console.log(`  界面清单：${surfacesFile}`)
console.log(`  依赖根：${path.resolve(root, config.depsRoot)}`)
if (!mcpUrl) console.log('  提示：未配置 MCP 端点，运行 publish 前设置 mcp.url 或 STITCH_MCP_URL')
if (!authUrl) console.log('  提示：未配置登录接口，代理将只透传；可用 AUTH_COOKIE 注入登录态')
console.log('下一步：补充 surfaces.json，启动开发环境，然后运行 capture.mjs')
