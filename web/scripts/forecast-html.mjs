/** Build a self-contained, local-only document. Nothing is written into the site's dist. */
import { createHash } from 'node:crypto'
import { readFile, realpath, stat, writeFile } from 'node:fs/promises'
import { dirname, isAbsolute, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { build } from 'vite'
import { MAX_SIZE, parseReport } from '../src/forecast/report.ts'

const [input, output] = process.argv.slice(2)
if (!input || !output || !/\.html$/i.test(output)) {
  throw new Error('请指定 JSON 报告和一个新 HTML 文件的路径')
}
const web = await realpath(fileURLToPath(new URL('..', import.meta.url)))
const directory = await realpath(dirname(resolve(output)))
const where = relative(web, directory)
if (!(where === '..' || where.startsWith('..' + sep) || isAbsolute(where))) {
  throw new Error('请选择 web 目录之外的本机位置，避免把报告打包进站点')
}
if ((await stat(input)).size > MAX_SIZE) throw new Error('报告超过 64 MiB')
const data = parseReport(await readFile(input, 'utf8'))
const payload = JSON.stringify(data).replaceAll('<', '\\u003c').replaceAll('>', '\\u003e').replaceAll('&', '\\u0026')
const result = await build({
  root: web, configFile: false, publicDir: false, envDir: false, logLevel: 'error',
  define: { 'process.env.NODE_ENV': JSON.stringify('production') },
  build: {
    write: false, cssCodeSplit: false, minify: true, sourcemap: false, copyPublicDir: false,
    lib: { entry: resolve(web, 'src/forecast/offline.tsx'), formats: ['iife'], name: 'LocalForecast' },
  },
})
const assets = [result].flat().flatMap(x => x.output)
const script = assets.filter(x => x.type === 'chunk')
const sheet = assets.filter(x => x.type === 'asset' && x.fileName.endsWith('.css'))
if (script.length !== 1 || sheet.length !== 1) throw new Error('没有得到独立的页面脚本与样式')
const js = script[0].code.replace(/<\/script/gi, '<\\/script').replaceAll('\r\n', '\n')
const css = String(sheet[0].source)
const integrity = createHash('sha256').update(js).digest('base64')
const html = `<!doctype html><html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-${integrity}'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'">
<title>预测工作台 · 本机报告</title>
<style>body{margin:0;background:#f5f7fb}#root{box-sizing:border-box;max-width:1260px;padding:clamp(12px,2.5vw,32px);margin:auto}${css}</style>
</head><body><div id="root">正在本机读取报告，请使用支持 JavaScript 的浏览器。</div>
<script id="forecast-report" type="application/json">${payload}</script>
<script>${js}</script></body></html>`
await writeFile(output, html, { flag: 'wx', encoding: 'utf8' })
console.log('本机报告已生成，共 ' + data.rows.length + ' 场。请妥善保管包含原始数据的 HTML。')
