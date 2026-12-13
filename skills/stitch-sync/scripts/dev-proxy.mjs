// 开发代理：为快照脚本提供已登录的页面，并可强制界面语言。
// 用法（在项目根或任意子目录执行）：node ~/.claude/skills/stitch-sync/scripts/dev-proxy.mjs
//   PROXY_PORT 端口覆盖（默认 proxy.authPort）
//   NO_COOKIE=1 不注入登录态（用于登录页）
//   AUTH_COOKIE 直接给出 Cookie 头，跳过登录请求（适配非标准认证）
//   API_BASE / UPSTREAM 覆盖配置中的后端与前端地址
import http from 'node:http'
import fs from 'node:fs'
import path from 'node:path'

import { loadConfig } from './lib/config.mjs'

const { root, config } = loadConfig()
const NO_COOKIE = process.env.NO_COOKIE === '1'
const PORT = Number(
    process.env.PROXY_PORT || (NO_COOKIE ? config.proxy.anonPort : config.proxy.authPort),
)
const UPSTREAM = process.env.UPSTREAM || config.devServer

function loadEnv() {
    const file = path.resolve(root, '.env')
    if (!fs.existsSync(file)) return {}
    return Object.fromEntries(
        fs
            .readFileSync(file, 'utf8')
            .split('\n')
            .map((line) => line.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*)\s*$/))
            .filter(Boolean)
            .map((m) => [m[1], m[2].replace(/^["']|["']$/g, '')]),
    )
}

async function login() {
    const auth = config.auth
    const env = { ...loadEnv(), ...process.env }
    const username = env[auth.usernameEnv] ?? ''
    const password = env[auth.passwordEnv] ?? ''
    if (!username || !password) {
        throw new Error(`登录凭据缺失：设置 ${auth.usernameEnv} 与 ${auth.passwordEnv}`)
    }
    const res = await fetch(auth.url, {
        method: auth.method || 'POST',
        headers: { 'Content-Type': 'application/json', ...(auth.headers || {}) },
        body: JSON.stringify({
            [auth.usernameField]: username,
            [auth.passwordField]: password,
        }),
    })
    if (!res.ok) throw new Error(`login failed: ${res.status}`)
    const cookies = res.headers.getSetCookie?.() || []
    return cookies.map((c) => c.split(';')[0]).join('; ')
}

let cookie = ''
if (!NO_COOKIE) {
    cookie = process.env.AUTH_COOKIE || (config.auth ? await login() : '')
    if (!cookie) {
        console.warn('未配置 auth 且没有 AUTH_COOKIE：代理不会注入登录态')
    }
}
console.log(`proxy on ${PORT} no_cookie=${NO_COOKIE} cookie_pairs=${cookie ? cookie.split('; ').length : 0}`)

const language = config.auth?.language
const INJECT =
    language?.storageKey && language?.value
        ? `<script>try{localStorage.setItem(${JSON.stringify(language.storageKey)},${JSON.stringify(language.value)})}catch(e){}</script>`
        : ''

http.createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => {
        const headers = { ...req.headers }
        delete headers.host
        delete headers['accept-encoding']
        delete headers.connection
        delete headers['content-length']
        if (!NO_COOKIE && req.url.startsWith('/api')) headers.cookie = cookie
        const upstream = http.request(UPSTREAM + req.url, { method: req.method, headers }, (up) => {
            const parts = []
            up.on('data', (c) => parts.push(c))
            up.on('end', () => {
                let body = Buffer.concat(parts)
                const type = up.headers['content-type'] || ''
                if (
                    INJECT &&
                    type.includes('text/html') &&
                    body.subarray(0, 4096).toString().toLowerCase().includes('<head')
                ) {
                    const text = body.toString()
                    const i = text.toLowerCase().indexOf('<head')
                    const j = text.indexOf('>', i) + 1
                    body = Buffer.from(text.slice(0, j) + INJECT + text.slice(j))
                }
                const out = { ...up.headers }
                delete out['transfer-encoding']
                delete out.connection
                delete out['content-length']
                res.writeHead(up.statusCode || 500, out)
                res.end(body)
            })
        })
        upstream.on('error', (err) => {
            res.writeHead(502)
            res.end(String(err))
        })
        if (chunks.length) upstream.write(Buffer.concat(chunks))
        upstream.end()
    })
}).listen(PORT, '127.0.0.1')
