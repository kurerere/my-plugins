// 开发代理：为快照脚本提供已登录的页面、WebSocket HMR 转发与语言/Token 注入。
// 用法（在项目根或任意子目录执行）：node <skill-dir>/scripts/dev-proxy.mjs
//   PROXY_PORT 端口覆盖（默认 proxy.authPort）
//   NO_COOKIE=1 / NO_AUTH=1 不注入登录态（用于登录页）
//   AUTH_COOKIE / AUTH_TOKEN 直接给出凭据，跳过登录请求
//   API_BASE / UPSTREAM 覆盖配置中的后端与前端地址
import http from 'node:http'
import https from 'node:https'
import net from 'node:net'
import tls from 'node:tls'

import { loadConfig, loadDotEnv } from './lib/config.mjs'

const { root, config } = loadConfig()
const NO_AUTH = process.env.NO_COOKIE === '1' || process.env.NO_AUTH === '1'
const PORT = Number(
    process.env.PROXY_PORT || (NO_AUTH ? config.proxy?.anonPort || 4311 : config.proxy?.authPort || 4310),
)
const UPSTREAM = process.env.UPSTREAM || config.devServer
const API_BASE = process.env.API_BASE || ''
const API_PREFIXES = Array.isArray(config.apiPrefixes) && config.apiPrefixes.length ? config.apiPrefixes : ['/api']
const auth = config.auth || { mode: 'none' }

function getByPath(obj, dotPath) {
    if (!dotPath) return undefined
    return String(dotPath)
        .split('.')
        .reduce((acc, k) => (acc && typeof acc === 'object' ? acc[k] : undefined), obj)
}

function isApiRequest(reqUrl) {
    const pathname = String(reqUrl || '').split('?')[0]
    return API_PREFIXES.some((prefix) => pathname.startsWith(prefix))
}

function resolveStorageScript() {
    const env = { ...loadDotEnv(root), ...process.env }
    const statements = []
    const lang = auth.language
    if (lang?.storageKey && lang?.value) {
        statements.push(`localStorage.setItem(${JSON.stringify(lang.storageKey)},${JSON.stringify(lang.value)});`)
    }
    if (!NO_AUTH && auth.mode === 'bearer' && auth.storageKey && bearerToken) {
        statements.push(`localStorage.setItem(${JSON.stringify(auth.storageKey)},${JSON.stringify(bearerToken)});`)
    }
    if (!NO_AUTH && auth.mode === 'storage' && auth.storage) {
        for (const [k, raw] of Object.entries(auth.storage.localStorage || {})) {
            const val = typeof raw === 'object' && raw !== null ? (raw.valueEnv ? env[raw.valueEnv] : raw.value) : raw
            if (val !== undefined && val !== '') {
                statements.push(`localStorage.setItem(${JSON.stringify(k)},${JSON.stringify(String(val))});`)
            }
        }
        for (const [k, raw] of Object.entries(auth.storage.sessionStorage || {})) {
            const val = typeof raw === 'object' && raw !== null ? (raw.valueEnv ? env[raw.valueEnv] : raw.value) : raw
            if (val !== undefined && val !== '') {
                statements.push(`sessionStorage.setItem(${JSON.stringify(k)},${JSON.stringify(String(val))});`)
            }
        }
    }
    return statements.length ? `<script>try{${statements.join('')}}catch(e){}</script>` : ''
}

let cookie = ''
let bearerToken = ''
let loginInFlight = null

function canAutoLogin() {
    if (NO_AUTH || !auth.url) return false
    return auth.mode === 'cookie' || auth.mode === 'bearer'
}

async function performLogin() {
    const env = { ...loadDotEnv(root), ...process.env }
    const username = env[auth.usernameEnv] ?? ''
    const password = env[auth.passwordEnv] ?? ''
    if (!username || !password) {
        throw new Error(`登录凭据缺失：设置 ${auth.usernameEnv} 与 ${auth.passwordEnv}`)
    }
    const res = await fetch(auth.url, {
        method: auth.method || 'POST',
        headers: { 'Content-Type': 'application/json', ...(auth.headers || {}) },
        body: JSON.stringify({
            [auth.usernameField || 'username']: username,
            [auth.passwordField || 'password']: password,
        }),
    })
    if (!res.ok) throw new Error(`login failed: ${res.status}`)
    if (auth.mode === 'bearer') {
        const data = await res.json()
        const token = getByPath(data, auth.tokenPath || 'token')
        if (!token) throw new Error(`登录响应中未找到 tokenPath=${auth.tokenPath || 'token'}`)
        bearerToken = String(token)
    } else {
        const cookies = res.headers.getSetCookie?.() || []
        cookie = cookies.map((c) => c.split(';')[0]).join('; ')
    }
}

async function refreshAuth() {
    if (!canAutoLogin()) return false
    if (!loginInFlight) {
        loginInFlight = performLogin().finally(() => {
            loginInFlight = null
        })
    }
    await loginInFlight
    return true
}

if (!NO_AUTH) {
    if (auth.mode === 'cookie') {
        cookie = process.env.AUTH_COOKIE || ''
        if (!cookie && auth.url) await refreshAuth()
        if (!cookie) console.warn('auth.mode=cookie 但未拿到 Cookie，代理将透传请求')
    } else if (auth.mode === 'bearer') {
        bearerToken = process.env.AUTH_TOKEN || ''
        if (!bearerToken && auth.url) await refreshAuth()
        if (!bearerToken) console.warn('auth.mode=bearer 但未拿到 Token，代理将透传请求')
    } else if (auth.mode === 'storage') {
        // storage 模式在 HTML <head> 注入 localStorage/sessionStorage
    }
}

function buildUpstreamTarget(reqUrl) {
    const base = API_BASE && isApiRequest(reqUrl) ? API_BASE : UPSTREAM
    return new URL(reqUrl, base)
}

function forwardHttp(req, res, rawBody, retried = false) {
    const targetUrl = buildUpstreamTarget(req.url)
    const transport = targetUrl.protocol === 'https:' ? https : http
    const headers = { ...req.headers }
    headers.host = targetUrl.host
    delete headers['accept-encoding']
    delete headers.connection
    delete headers['content-length']

    if (!NO_AUTH && (auth.injectOnAll || isApiRequest(req.url))) {
        if (auth.mode === 'cookie' && cookie) headers.cookie = cookie
        if (auth.mode === 'bearer' && bearerToken) headers.authorization = `Bearer ${bearerToken}`
    }

    const upstream = transport.request(
        targetUrl,
        { method: req.method, headers, rejectUnauthorized: false },
        (up) => {
            const parts = []
            up.on('data', (c) => parts.push(c))
            up.on('end', async () => {
                if (up.statusCode === 401 && !retried && !NO_AUTH && isApiRequest(req.url) && canAutoLogin()) {
                    try {
                        await refreshAuth()
                        forwardHttp(req, res, rawBody, true)
                        return
                    } catch {
                        // 刷新失败时把原始 401 返回给调用方
                    }
                }
                let body = Buffer.concat(parts)
                const type = up.headers['content-type'] || ''
                const inject = resolveStorageScript()
                if (
                    inject &&
                    type.includes('text/html') &&
                    body.subarray(0, 4096).toString().toLowerCase().includes('<head')
                ) {
                    const text = body.toString()
                    const i = text.toLowerCase().indexOf('<head')
                    const j = text.indexOf('>', i) + 1
                    body = Buffer.from(text.slice(0, j) + inject + text.slice(j))
                }
                const out = { ...up.headers }
                delete out['transfer-encoding']
                delete out.connection
                delete out['content-length']
                res.writeHead(up.statusCode || 500, out)
                res.end(body)
            })
        },
    )
    upstream.on('error', (err) => {
        res.writeHead(502)
        res.end(String(err))
    })
    if (rawBody.length) upstream.write(rawBody)
    upstream.end()
}

const server = http.createServer((req, res) => {
    const chunks = []
    req.on('data', (c) => chunks.push(c))
    req.on('end', () => forwardHttp(req, res, Buffer.concat(chunks), false))
})

server.on('upgrade', (req, clientSocket, head) => {
    const targetUrl = buildUpstreamTarget(req.url)
    const port = Number(targetUrl.port) || (targetUrl.protocol === 'https:' ? 443 : 80)
    const onConnect = (upstreamSocket) => {
        const lines = [`${req.method} ${targetUrl.pathname}${targetUrl.search} HTTP/${req.httpVersion}`]
        for (let i = 0; i < req.rawHeaders.length; i += 2) {
            const k = req.rawHeaders[i]
            const v = k.toLowerCase() === 'host' ? targetUrl.host : req.rawHeaders[i + 1]
            lines.push(`${k}: ${v}`)
        }
        lines.push('', '')
        upstreamSocket.write(lines.join('\r\n'))
        if (head?.length) upstreamSocket.write(head)
        upstreamSocket.pipe(clientSocket)
        clientSocket.pipe(upstreamSocket)
    }
    const upstreamSocket =
        targetUrl.protocol === 'https:'
            ? tls.connect({ host: targetUrl.hostname, port, rejectUnauthorized: false }, () =>
                  onConnect(upstreamSocket),
              )
            : net.connect({ host: targetUrl.hostname, port }, () => onConnect(upstreamSocket))
    upstreamSocket.on('error', () => clientSocket.destroy())
    clientSocket.on('error', () => upstreamSocket.destroy())
})

server.listen(PORT, '127.0.0.1', () => {
    console.log(
        `proxy on ${PORT} mode=${NO_AUTH ? 'anon' : auth.mode} upstream=${UPSTREAM} cookie_pairs=${cookie ? cookie.split('; ').length : 0} bearer=${Boolean(bearerToken)}`,
    )
})
