// 设计系统 Token 审计工具：比对 DESIGN.md 与本地 CSS 变量 / Tailwind 配置之间的偏移。
// 用法：node <skill-dir>/scripts/tokens.mjs audit [--json]
import fs from 'node:fs'
import path from 'node:path'

import { loadConfig } from './lib/config.mjs'

const { root, config, cacheDir, designFile } = loadConfig()
const args = process.argv.slice(2)
const cmd = args[0] || 'audit'
const jsonOut = args.includes('--json')

if (cmd !== 'audit') {
    console.error('用法：node tokens.mjs audit [--json]')
    process.exit(1)
}

if (!designFile || !fs.existsSync(designFile)) {
    console.error('未找到 DESIGN.md：请在 .stitch/config.json 配置 designFile 或创建 DESIGN.md')
    process.exit(1)
}

function resolveCodeTokenFiles() {
    if (Array.isArray(config.designTokens) && config.designTokens.length) {
        return config.designTokens
            .map((rel) => path.resolve(root, rel))
            .filter((p) => fs.existsSync(p))
    }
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
    return candidates.map((rel) => path.resolve(root, rel)).filter((p) => fs.existsSync(p))
}

function normVal(val) {
    return String(val || '')
        .replace(/[`'"]/g, '')
        .replace(/\s+/g, ' ')
        .trim()
        .toLowerCase()
}

function extractTokensFromText(text) {
    const cssVars = {}
    const colors = new Set()
    const fonts = new Set()
    const radii = new Set()

    // CSS custom properties: --token-name: value;
    for (const m of text.matchAll(/(--[a-zA-Z0-9_-]+)\s*:\s*([^;{}\n`]+)/g)) {
        const key = m[1].trim()
        const val = m[2].replace(/[`'"]/g, '').replace(/\s+/g, ' ').trim()
        if (val) cssVars[key] = val
    }

    // Markdown table or inline code declarations: `--primary` | `#2563eb` or `--radius: 8px`
    for (const m of text.matchAll(/`(--[a-zA-Z0-9_-]+)`\s*(?:\||:|：|=)\s*`([^`\n]+)`/g)) {
        cssVars[m[1].trim()] = m[2].trim()
    }

    for (const m of text.matchAll(/#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b/g)) {
        colors.add(m[0].toLowerCase())
    }
    for (const m of text.matchAll(/font-family\s*:\s*([^;{}\n`]+)/gi)) {
        fonts.add(normVal(m[1]))
    }
    for (const m of text.matchAll(/border-radius\s*:\s*([^;{}\n`]+)/gi)) {
        radii.add(normVal(m[1]))
    }

    return {
        cssVars,
        colors: [...colors].sort(),
        fonts: [...fonts].sort(),
        radii: [...radii].sort(),
    }
}

const designText = fs.readFileSync(designFile, 'utf8')
const designTokens = extractTokensFromText(designText)

const codeFiles = resolveCodeTokenFiles()
if (!codeFiles.length) {
    console.error('未找到本地 Token 文件：请在 .stitch/config.json 配置 designTokens 数组')
    process.exit(1)
}

const codeCssVars = {}
const codeColors = new Set()
const codeFonts = new Set()
const codeRadii = new Set()

for (const file of codeFiles) {
    const parsed = extractTokensFromText(fs.readFileSync(file, 'utf8'))
    Object.assign(codeCssVars, parsed.cssVars)
    for (const c of parsed.colors) codeColors.add(c)
    for (const f of parsed.fonts) codeFonts.add(f)
    for (const r of parsed.radii) codeRadii.add(r)
}

const onlyInDesignMd = {}
const onlyInCode = {}
const mismatched = []
const matched = []

const allKeys = new Set([...Object.keys(designTokens.cssVars), ...Object.keys(codeCssVars)])
for (const key of [...allKeys].sort()) {
    const inDesign = key in designTokens.cssVars
    const inCode = key in codeCssVars
    if (inDesign && !inCode) onlyInDesignMd[key] = designTokens.cssVars[key]
    else if (!inDesign && inCode) onlyInCode[key] = codeCssVars[key]
    else if (normVal(designTokens.cssVars[key]) !== normVal(codeCssVars[key])) {
        mismatched.push({
            name: key,
            designValue: designTokens.cssVars[key],
            codeValue: codeCssVars[key],
        })
    } else {
        matched.push(key)
    }
}

const designColorSet = new Set(designTokens.colors)
const colorsOnlyInDesign = designTokens.colors.filter((c) => !codeColors.has(c))
const colorsOnlyInCode = [...codeColors].filter((c) => !designColorSet.has(c))

const result = {
    designFile: path.relative(root, designFile),
    codeFiles: codeFiles.map((f) => path.relative(root, f)),
    cssVars: { matched, mismatched, onlyInDesignMd, onlyInCode },
    colors: {
        onlyInDesignMd: colorsOnlyInDesign,
        onlyInCode: colorsOnlyInCode,
    },
    fonts: { design: designTokens.fonts, code: [...codeFonts].sort() },
    radii: { design: designTokens.radii, code: [...codeRadii].sort() },
}

const lines = [
    '# 设计系统 Token 审计报告',
    `- **DESIGN.md**: \`${result.designFile}\``,
    `- **代码 Token 文件**: ${result.codeFiles.map((f) => `\`${f}\``).join(', ')}`,
    '',
    `## CSS 变量对齐（一致 ${matched.length}，冲突 ${mismatched.length}，仅文档 ${Object.keys(onlyInDesignMd).length}，仅代码 ${Object.keys(onlyInCode).length}）`,
]
for (const m of mismatched) {
    lines.push(`- [MISMATCH] \`${m.name}\`: DESIGN.md=\`${m.designValue}\` vs 代码=\`${m.codeValue}\``)
}
for (const [k, v] of Object.entries(onlyInDesignMd)) {
    lines.push(`- [ONLY_IN_DESIGN] \`${k}\`: \`${v}\``)
}
for (const [k, v] of Object.entries(onlyInCode)) {
    lines.push(`- [ONLY_IN_CODE] \`${k}\`: \`${v}\``)
}
lines.push('')
lines.push('## 色值偏移')
lines.push(`- 仅在 DESIGN.md: ${colorsOnlyInDesign.length ? colorsOnlyInDesign.map((c) => `\`${c}\``).join(', ') : '无'}`)
lines.push(`- 仅在代码: ${colorsOnlyInCode.length ? colorsOnlyInCode.map((c) => `\`${c}\``).join(', ') : '无'}`)

fs.mkdirSync(cacheDir, { recursive: true })
const reportFile = path.join(cacheDir, 'tokens-audit.md')
fs.writeFileSync(reportFile, lines.join('\n') + '\n', 'utf8')

if (jsonOut) {
    console.log(JSON.stringify({ ...result, reportFile }, null, 2))
} else {
    console.log(lines.join('\n'))
    console.log(`\n报告已写入：${reportFile}`)
}
