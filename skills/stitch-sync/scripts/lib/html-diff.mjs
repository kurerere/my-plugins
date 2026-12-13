// 零依赖 HTML / CSS / Token 结构化摘要与 Diff 引擎。
// 把数百 KB 的自包含快照压缩为精简的视觉与结构差异报告，供 Agent 精准回流改代码。
import crypto from 'node:crypto'

const ENTITY_MAP = {
    '&amp;': '&',
    '&lt;': '<',
    '&gt;': '>',
    '&quot;': '"',
    '&#39;': "'",
    '&apos;': "'",
    '&nbsp;': ' ',
}

function decodeEntities(str) {
    return String(str || '').replace(/&(?:amp|lt|gt|quot|#39|apos|nbsp);/g, (m) => ENTITY_MAP[m] || m)
}

function collapseWs(str) {
    return String(str || '').replace(/\s+/g, ' ').trim()
}

function stripTags(html) {
    return collapseWs(decodeEntities(String(html || '').replace(/<[^>]+>/g, ' ')))
}

/** 清理脚本与 @font-face，并把 base64 data URI 折叠为确定性指纹，保留资产变更信号。 */
export function sanitizeHtml(html) {
    return String(html || '')
        .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '')
        .replace(/@font-face\s*\{[^{}]*\}/gs, '')
        .replace(/data:([a-zA-Z0-9.+/-]+)(?:;[^;,)]*)?;base64,([A-Za-z0-9+/=\s]+)/g, (_, mime, b64) => {
            const clean = b64.replace(/\s+/g, '')
            const hash = crypto.createHash('sha256').update(clean).digest('hex').slice(0, 8)
            const kb = ((clean.length * 3) / 4 / 1024).toFixed(1)
            return `data-fingerprint:${mime}:${hash}:${kb}KB`
        })
}

function parseAttrs(attrString) {
    const attrs = {}
    const re = /([a-zA-Z0-9_:-]+)\s*(?:=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g
    let m
    while ((m = re.exec(attrString))) {
        const key = m[1].toLowerCase()
        const val = m[2] ?? m[3] ?? m[4] ?? ''
        attrs[key] = decodeEntities(val)
    }
    return attrs
}

function extractStylesAndTokens(sanitized) {
    const cssChunks = []
    for (const m of sanitized.matchAll(/<style\b[^>]*>([\s\S]*?)<\/style>/gi)) {
        cssChunks.push(m[1])
    }
    for (const m of sanitized.matchAll(/\bstyle\s*=\s*"([^"]*)"/gi)) {
        cssChunks.push(m[1])
    }
    const cssText = cssChunks.join('\n')

    const cssVars = {}
    for (const m of cssText.matchAll(/(--[a-zA-Z0-9_-]+)\s*:\s*([^;{}]+)/g)) {
        cssVars[m[1]] = collapseWs(m[2])
    }

    const colors = new Set()
    for (const m of cssText.matchAll(/#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b/g)) {
        colors.add(m[0].toLowerCase())
    }
    for (const m of cssText.matchAll(/\brgba?\(\s*\d+\s*,\s*\d+\s*,\s*\d+(?:\s*[,/]\s*[\d.]+%?)?\s*\)/gi)) {
        colors.add(collapseWs(m[0].toLowerCase()))
    }
    for (const m of cssText.matchAll(/\bhsla?\([^)]+\)/gi)) {
        colors.add(collapseWs(m[0].toLowerCase()))
    }

    const fontFamilies = new Set()
    for (const m of cssText.matchAll(/font-family\s*:\s*([^;{}]+)/gi)) {
        fontFamilies.add(collapseWs(m[1]))
    }

    const fontSizes = new Set()
    for (const m of cssText.matchAll(/font-size\s*:\s*([^;{}]+)/gi)) {
        fontSizes.add(collapseWs(m[1]))
    }

    const radii = new Set()
    for (const m of cssText.matchAll(/border-radius\s*:\s*([^;{}]+)/gi)) {
        radii.add(collapseWs(m[1]))
    }

    return {
        cssVars: Object.fromEntries(Object.entries(cssVars).sort((a, b) => a[0].localeCompare(b[0]))),
        colors: [...colors].sort(),
        fontFamilies: [...fontFamilies].sort(),
        fontSizes: [...fontSizes].sort(),
        radii: [...radii].sort(),
    }
}

function extractBodyContent(sanitized) {
    const bodyMatch = sanitized.match(/<body\b[^>]*>([\s\S]*?)<\/body>/i)
    const body = bodyMatch ? bodyMatch[1] : sanitized
    return body
        .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, '')
        .replace(/<noscript\b[^>]*>[\s\S]*?<\/noscript>/gi, '')
        .replace(/<svg\b[^>]*>[\s\S]*?<\/svg>/gi, '<svg-placeholder />')
}

function extractStructureAndTexts(sanitized) {
    const cleanBody = extractBodyContent(sanitized)
    const interactiveTags = new Set([
        'header',
        'nav',
        'main',
        'aside',
        'footer',
        'section',
        'h1',
        'h2',
        'h3',
        'h4',
        'h5',
        'h6',
        'button',
        'a',
        'input',
        'select',
        'textarea',
        'form',
        'table',
        'dialog',
    ])
    const interestingRoles = new Set(['dialog', 'alertdialog', 'tab', 'tabpanel', 'alert', 'navigation', 'banner'])

    const structure = []
    const structureSeen = new Set()
    const tagRe = /<([a-zA-Z0-9-]+)([^>]*)>/g
    let m
    while ((m = tagRe.exec(cleanBody))) {
        const tag = m[1].toLowerCase()
        if (tag === 'svg-placeholder') continue
        const rawAttrs = m[2] || ''
        const attrs = parseAttrs(rawAttrs)
        const role = (attrs.role || '').toLowerCase()
        if (!interactiveTags.has(tag) && !interestingRoles.has(role)) continue

        // 提取直到下一个同名闭合标签或短片段中的文本
        const after = cleanBody.slice(m.index + m[0].length, m.index + m[0].length + 600)
        const closeIdx = after.search(new RegExp(`</${tag}\\b`, 'i'))
        const snippet = closeIdx >= 0 ? stripTags(after.slice(0, closeIdx)).slice(0, 80) : ''

        const parts = [tag]
        if (attrs.role) parts.push(`role=${attrs.role}`)
        if (attrs.type) parts.push(`type=${attrs.type}`)
        if (attrs['aria-label']) parts.push(`aria="${attrs['aria-label']}"`)
        if (attrs.placeholder) parts.push(`placeholder="${attrs.placeholder}"`)
        if (attrs.class) {
            const cls = attrs.class.split(/\s+/).filter(Boolean).slice(0, 4).join('.')
            if (cls) parts.push(`.${cls}`)
        }
        if (snippet) parts.push(`"${snippet}"`)
        const sig = parts.join(' ')
        if (!structureSeen.has(sig)) {
            structureSeen.add(sig)
            structure.push(sig)
        }
    }

    // 提取有意义的文本片段（按块级/行内边界切分）
    const texts = []
    const textSeen = new Set()
    const withoutTags = cleanBody
        .replace(/<!--[\s\S]*?-->/g, '')
        .replace(/<svg-placeholder\s*\/>/g, '\n')
        .replace(/<(?:br|hr|p|div|li|tr|td|th|h[1-6]|section|article|header|footer|button|a|label|span)\b[^>]*>/gi, '\n')
        .replace(/<[^>]+>/g, ' ')
    for (const rawLine of decodeEntities(withoutTags).split(/\n+/)) {
        const text = collapseWs(rawLine)
        if (!text || text.length < 2) continue
        if (!textSeen.has(text)) {
            textSeen.add(text)
            texts.push(text)
        }
    }

    return { structure, texts }
}

function extractAssets(sanitized) {
    const assets = new Set()
    for (const m of sanitized.matchAll(/data-fingerprint:[^\s"')>]+/g)) {
        assets.add(m[0])
    }
    for (const m of sanitized.matchAll(/<img\b[^>]*\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)')/gi)) {
        const src = m[1] ?? m[2] ?? ''
        if (src && !src.startsWith('data-fingerprint:')) assets.add(`img:${src}`)
    }
    const svgCount = (sanitized.match(/<svg\b/gi) || []).length
    return { assets: [...assets].sort(), svgCount }
}

/** 从快照 HTML 提取精简结构、文本、Token 与资产摘要。 */
export function extractSummary(html) {
    const sanitized = sanitizeHtml(html)
    const titleMatch = sanitized.match(/<title\b[^>]*>([\s\S]*?)<\/title>/i)
    const title = titleMatch ? collapseWs(decodeEntities(titleMatch[1])) : ''
    const tokens = extractStylesAndTokens(sanitized)
    const { structure, texts } = extractStructureAndTexts(sanitized)
    const { assets, svgCount } = extractAssets(sanitized)
    return { title, tokens, structure, texts, assets, svgCount }
}

function diffLists(baseList, targetList) {
    const baseSet = new Set(baseList)
    const targetSet = new Set(targetList)
    return {
        added: targetList.filter((item) => !baseSet.has(item)),
        removed: baseList.filter((item) => !targetSet.has(item)),
    }
}

function diffRecords(baseObj, targetObj) {
    const added = {}
    const removed = {}
    const changed = {}
    const keys = new Set([...Object.keys(baseObj), ...Object.keys(targetObj)])
    for (const k of [...keys].sort()) {
        if (!(k in baseObj)) added[k] = targetObj[k]
        else if (!(k in targetObj)) removed[k] = baseObj[k]
        else if (baseObj[k] !== targetObj[k]) changed[k] = { from: baseObj[k], to: targetObj[k] }
    }
    return { added, removed, changed }
}

/** 对比基线与远端快照，生成结构化差异和紧凑 Markdown 报告。 */
export function diffSnapshots(baseHtml, targetHtml, meta = {}) {
    const base = extractSummary(baseHtml)
    const target = extractSummary(targetHtml)

    const cssVars = diffRecords(base.tokens.cssVars, target.tokens.cssVars)
    const colors = diffLists(base.tokens.colors, target.tokens.colors)
    const fontFamilies = diffLists(base.tokens.fontFamilies, target.tokens.fontFamilies)
    const fontSizes = diffLists(base.tokens.fontSizes, target.tokens.fontSizes)
    const radii = diffLists(base.tokens.radii, target.tokens.radii)
    const texts = diffLists(base.texts, target.texts)
    const structure = diffLists(base.structure, target.structure)
    const assets = diffLists(base.assets, target.assets)

    const titleChanged = base.title !== target.title
    const svgDelta = target.svgCount - base.svgCount

    const changed =
        titleChanged ||
        svgDelta !== 0 ||
        Object.keys(cssVars.added).length > 0 ||
        Object.keys(cssVars.removed).length > 0 ||
        Object.keys(cssVars.changed).length > 0 ||
        colors.added.length > 0 ||
        colors.removed.length > 0 ||
        fontFamilies.added.length > 0 ||
        fontFamilies.removed.length > 0 ||
        fontSizes.added.length > 0 ||
        fontSizes.removed.length > 0 ||
        radii.added.length > 0 ||
        radii.removed.length > 0 ||
        texts.added.length > 0 ||
        texts.removed.length > 0 ||
        structure.added.length > 0 ||
        structure.removed.length > 0 ||
        assets.added.length > 0 ||
        assets.removed.length > 0

    const lines = []
    lines.push(`# Stitch 差异报告: ${meta.slug || meta.sourceUri || 'screen'}`)
    if (meta.sourceUri) lines.push(`- **sourceUri**: \`${meta.sourceUri}\``)
    if (meta.route) lines.push(`- **route**: \`${meta.route}\``)
    if (meta.localComponent) lines.push(`- **localComponent**: \`${meta.localComponent}\``)
    if (meta.canvasNodeId) lines.push(`- **canvasNodeId**: \`${meta.canvasNodeId}\``)
    if (meta.remoteEtag) lines.push(`- **remoteEtag**: \`${meta.remoteEtag}\``)
    lines.push('')

    if (!changed) {
        lines.push('未检测到结构、文案、样式 Token 或资产差异（可能仅空白或字体外链顺序变化）。')
    } else {
        if (titleChanged) {
            lines.push(`## 页面标题\n- \`${base.title}\` -> \`${target.title}\`\n`)
        }
        const hasTokenDiff =
            Object.keys(cssVars.added).length ||
            Object.keys(cssVars.removed).length ||
            Object.keys(cssVars.changed).length ||
            colors.added.length ||
            colors.removed.length ||
            fontFamilies.added.length ||
            fontFamilies.removed.length ||
            fontSizes.added.length ||
            fontSizes.removed.length ||
            radii.added.length ||
            radii.removed.length
        if (hasTokenDiff) {
            lines.push('## 视觉 Token 变更')
            for (const [k, v] of Object.entries(cssVars.changed)) {
                lines.push(`- 变量变更 \`${k}\`: \`${v.from}\` -> \`${v.to}\``)
            }
            for (const [k, v] of Object.entries(cssVars.added)) {
                lines.push(`- 新增变量 \`${k}\`: \`${v}\``)
            }
            for (const [k, v] of Object.entries(cssVars.removed)) {
                lines.push(`- 移除变量 \`${k}\`: \`${v}\``)
            }
            if (colors.added.length) lines.push(`- 新增颜色: ${colors.added.slice(0, 20).map((c) => `\`${c}\``).join(', ')}`)
            if (colors.removed.length) lines.push(`- 移除颜色: ${colors.removed.slice(0, 20).map((c) => `\`${c}\``).join(', ')}`)
            if (fontFamilies.added.length) lines.push(`- 新增字体: ${fontFamilies.added.map((f) => `\`${f}\``).join(', ')}`)
            if (fontFamilies.removed.length) lines.push(`- 移除字体: ${fontFamilies.removed.map((f) => `\`${f}\``).join(', ')}`)
            if (fontSizes.added.length) lines.push(`- 新增字号: ${fontSizes.added.map((s) => `\`${s}\``).join(', ')}`)
            if (fontSizes.removed.length) lines.push(`- 移除字号: ${fontSizes.removed.map((s) => `\`${s}\``).join(', ')}`)
            if (radii.added.length) lines.push(`- 新增圆角: ${radii.added.map((r) => `\`${r}\``).join(', ')}`)
            if (radii.removed.length) lines.push(`- 移除圆角: ${radii.removed.map((r) => `\`${r}\``).join(', ')}`)
            lines.push('')
        }
        if (texts.added.length || texts.removed.length) {
            lines.push('## 文案变更')
            for (const t of texts.added.slice(0, 40)) lines.push(`- [+] ${t}`)
            for (const t of texts.removed.slice(0, 40)) lines.push(`- [-] ${t}`)
            lines.push('')
        }
        if (structure.added.length || structure.removed.length) {
            lines.push('## DOM / 交互结构变更')
            for (const s of structure.added.slice(0, 40)) lines.push(`- [+] ${s}`)
            for (const s of structure.removed.slice(0, 40)) lines.push(`- [-] ${s}`)
            lines.push('')
        }
        if (assets.added.length || assets.removed.length || svgDelta !== 0) {
            lines.push('## 资产与图标变更')
            if (svgDelta !== 0) lines.push(`- 内联 SVG 数量: ${base.svgCount} -> ${target.svgCount}`)
            for (const a of assets.added.slice(0, 20)) lines.push(`- [+] ${a}`)
            for (const a of assets.removed.slice(0, 20)) lines.push(`- [-] ${a}`)
            lines.push('')
        }
    }

    return {
        changed,
        stats: {
            baseBytes: Buffer.byteLength(String(baseHtml || ''), 'utf8'),
            targetBytes: Buffer.byteLength(String(targetHtml || ''), 'utf8'),
            titleChanged,
            svgDelta,
        },
        tokens: { cssVars, colors, fontFamilies, fontSizes, radii },
        texts,
        structure,
        assets,
        markdown: lines.join('\n'),
    }
}

/** 为本地尚无基线的新 Stitch 界面生成精简蓝图。 */
export function describeNewScreen(html, meta = {}) {
    const summary = extractSummary(html)
    const lines = []
    lines.push(`# Stitch 新增界面蓝图: ${meta.slug || meta.sourceUri || 'new-screen'}`)
    if (meta.sourceUri) lines.push(`- **sourceUri**: \`${meta.sourceUri}\``)
    if (meta.remoteEtag) lines.push(`- **remoteEtag**: \`${meta.remoteEtag}\``)
    if (summary.title) lines.push(`- **title**: ${summary.title}`)
    lines.push('')
    lines.push('## 交互与语义骨架')
    for (const s of summary.structure.slice(0, 50)) lines.push(`- ${s}`)
    lines.push('')
    lines.push('## 文本清单')
    for (const t of summary.texts.slice(0, 50)) lines.push(`- ${t}`)
    lines.push('')
    lines.push('## 视觉 Token 概览')
    if (Object.keys(summary.tokens.cssVars).length) {
        for (const [k, v] of Object.entries(summary.tokens.cssVars).slice(0, 30)) {
            lines.push(`- \`${k}\`: \`${v}\``)
        }
    }
    if (summary.tokens.colors.length) {
        lines.push(`- 颜色样本: ${summary.tokens.colors.slice(0, 15).map((c) => `\`${c}\``).join(', ')}`)
    }
    if (summary.tokens.fontFamilies.length) {
        lines.push(`- 字体族: ${summary.tokens.fontFamilies.slice(0, 8).map((f) => `\`${f}\``).join(', ')}`)
    }
    if (summary.assets.length || summary.svgCount) {
        lines.push('')
        lines.push(`## 资产 (${summary.assets.length} 项图片, ${summary.svgCount} 个 SVG)`)
        for (const a of summary.assets.slice(0, 20)) lines.push(`- ${a}`)
    }
    return { summary, markdown: lines.join('\n') }
}
