// Streamable HTTP MCP 客户端：仅在宿主显式提供 STITCH_MCP_URL 时使用。
// 支持多行 SSE 响应解析、Bearer/自定义 Header 鉴权，以及幂等工具的指数退避重试。

const DISCOVERED_TOOLS = [
    'file_save',
    'file_list',
    'file_get',
    'canvas_list',
    'canvas_add',
    'canvas_resize',
    'canvas_set',
    'canvas_show',
    'comment_list_threads',
    'comment_create',
    'comment_resolve_thread',
]

const ALWAYS_IDEMPOTENT = new Set([
    'file_save',
    'file_list',
    'file_get',
    'canvas_list',
    'canvas_show',
    'comment_list_threads',
])

export function parseJsonRpcResponse(rawText, expectedId, contentType = '') {
    const text = String(rawText || '').trim()
    if (!text) return {}
    const ct = String(contentType || '').toLowerCase()
    const looksLikeJson = text.startsWith('{') || text.startsWith('[')
    if (ct.includes('application/json') || (!ct.includes('text/event-stream') && looksLikeJson)) {
        return JSON.parse(text)
    }
    const messages = []
    let buffer = []
    for (const line of text.split(/\r?\n/)) {
        if (line.startsWith('data:')) {
            buffer.push(line.slice(5).trimStart())
        } else if (line.trim() === '' && buffer.length) {
            const joined = buffer.join('\n').trim()
            buffer = []
            if (joined && joined !== '[DONE]') {
                try {
                    messages.push(JSON.parse(joined))
                } catch {
                    // 忽略非 JSON 事件负载
                }
            }
        }
    }
    if (buffer.length) {
        const joined = buffer.join('\n').trim()
        if (joined && joined !== '[DONE]') {
            try {
                messages.push(JSON.parse(joined))
            } catch {
                // 忽略尾部非 JSON 负载
            }
        }
    }
    if (messages.length === 0 && looksLikeJson) {
        return JSON.parse(text)
    }
    if (expectedId !== undefined) {
        const matched = messages.find((m) => m && m.id === expectedId)
        if (matched) return matched
    }
    return messages[messages.length - 1] || {}
}

function buildHeaders(sid) {
    const headers = {
        'Content-Type': 'application/json',
        Accept: 'application/json, text/event-stream',
    }
    if (process.env.STITCH_MCP_TOKEN) {
        headers.Authorization = `Bearer ${process.env.STITCH_MCP_TOKEN}`
    }
    if (process.env.STITCH_MCP_HEADERS) {
        try {
            Object.assign(headers, JSON.parse(process.env.STITCH_MCP_HEADERS))
        } catch (err) {
            throw new Error(`STITCH_MCP_HEADERS 不是合法 JSON：${err.message}`)
        }
    }
    if (sid) headers['Mcp-Session-Id'] = sid
    return headers
}

export function createMcpClient(mcpUrl) {
    if (!mcpUrl) {
        throw new Error('缺少 STITCH_MCP_URL，无法直接连接 HTTP MCP')
    }
    let sid = null
    let rid = 10
    const tools = new Map()

    async function post(payload) {
        const res = await fetch(mcpUrl, {
            method: 'POST',
            headers: buildHeaders(sid),
            body: JSON.stringify(payload),
        })
        sid = res.headers.get('mcp-session-id') || sid
        const text = await res.text()
        if (!res.ok) {
            throw new Error(`MCP HTTP ${res.status}: ${text.slice(0, 200)}`)
        }
        return parseJsonRpcResponse(text, payload.id, res.headers.get('content-type') || '')
    }

    async function connect() {
        sid = null
        await post({
            jsonrpc: '2.0',
            id: 1,
            method: 'initialize',
            params: {
                protocolVersion: '2025-06-18',
                capabilities: {},
                clientInfo: { name: 'stitch-sync', version: '2.0.0' },
            },
        })
        await post({ jsonrpc: '2.0', method: 'notifications/initialized' }).catch(() => {})
        const names = []
        let cursor
        do {
            const listed = await post({
                jsonrpc: '2.0',
                id: ++rid,
                method: 'tools/list',
                params: cursor ? { cursor } : {},
            })
            names.push(...(listed.result?.tools || []).map((t) => t.name))
            cursor = listed.result?.nextCursor
        } while (cursor)

        for (const base of DISCOVERED_TOOLS) {
            const found = names.find((name) => name === base || name.endsWith(`__${base}`))
            if (found) tools.set(base, found)
        }
        if (!tools.has('file_save')) {
            throw new Error(`Stitch MCP 未暴露 file_save：${mcpUrl}`)
        }
        return tools
    }

    async function callOnce(name, arguments_) {
        const res = await post({
            jsonrpc: '2.0',
            id: ++rid,
            method: 'tools/call',
            params: { name: tools.get(name) || name, arguments: arguments_ },
        })
        if (res.error) throw new Error(`${name}: ${JSON.stringify(res.error)}`)
        if (res.result?.isError) {
            const errText = (res.result?.content || []).map((c) => c.text).join('\n')
            throw new Error(`${name}: ${errText || 'tool returned isError'}`)
        }
        const text = (res.result?.content || [])
            .filter((c) => c.type === 'text')
            .map((c) => c.text)
            .join('\n')
        if (text) {
            try {
                return JSON.parse(text)
            } catch {
                return { text }
            }
        }
        return res.result?.structuredContent ?? {}
    }

    async function call(name, arguments_) {
        const isIdempotent =
            ALWAYS_IDEMPOTENT.has(name) || (name === 'canvas_add' && Boolean(arguments_?.requestId))
        const attempts = isIdempotent ? 5 : 1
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

    return { connect, call, tools }
}
