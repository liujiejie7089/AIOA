// Markdown 容错渲染 + 流式实时排版验证（2026-12-06 用户截图「展示内容对用户不友好」）
//
// 截图里的真实问题（已逐条复现）：
//   ① 无表头表格：`|---:|---:|` 在首行、且与数据行隔空行 ⇒ 整张表裸 pipe
//   ② 二列表格无分隔行：`| 关联项目 | 国家级（5）| 汇总 |` ⇒ 裸 pipe
//   ③ 超长 `**...**`（60 字）超 ansInline 的 {1,40} 上限 ⇒ 裸星号
//   ④ 标题粘句尾：`…传统技艺。## 二、` ⇒ ## 不在行首，识别不了
//   ⑤ 内容冗余（「本轮未取得」重复、16 市名塞一个单元格）—— 生成侧问题，本脚本不覆盖
//
// 判据：
//   T1 normalizeAnswerMarkdown 存在且在 formatAnswer 入口被调用
//   T2 无表头表格（含分隔行后空行）渲染成 table 且数据行齐全
//   T3 无分隔行的连续 pipe 行补分隔行后渲染成 table
//   T4 超长加粗渲染成 <b>，无裸星号
//   T5 粘句尾的 ## 标题被顶到行首并渲染成 ans-h
//   T6 流式 onDelta 走 formatAnswer 实时排版（两形态）+ rAF 节流
//   T7 正常 markdown 不受影响（不能为了容错把标准表格改坏）
const fs = require('fs');
const path = require('path');

const src = fs.readFileSync(path.resolve(__dirname, '../user-client/index.html'), 'utf8');

let pass = 0, fail = 0;
function check(name, cond, detail) {
  if (cond) { pass++; console.log('  ✓ ' + name); }
  else { fail++; console.log('  ✗ ' + name + (detail ? '  → ' + detail : '')); }
}
function extractFn(tag) {
  const s = src.indexOf(tag);
  if (s < 0) return null;
  const i = src.indexOf('{', s);
  let depth = 0, rest = '';
  for (let j = i; j < src.length; j++) {
    const ch = src[j];
    if (ch === '{') depth++;
    else if (ch === '}') { depth--; if (depth === 0) { rest += '}'; break; } }
    rest += ch;
  }
  return src.slice(s, i) + rest;
}
const codeOnly = src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');

console.log('=== T1 预处理接入 ===');
check('normalizeAnswerMarkdown 已定义', /function\s+normalizeAnswerMarkdown\s*\(/.test(src));
check('formatAnswer 入口调用 normalizeAnswerMarkdown',
  /formatAnswer\(raw\)\{\s*const lines = normalizeAnswerMarkdown\(raw\)/.test(codeOnly));
check('ansInline 加粗上限放宽到 200', /\*\*\(\[\^\*\]\n?\{1,200\}\)\*\*/.test(src) || /\{1,200\}/.test(src));

console.log('\n=== T2–T5 真实函数体执行 ===');
const esc = (src.match(/const esc = s =>.*/) || [''])[0];
const img1 = (src.match(/var ANS_IMG_LINE_RE =.*/) || [''])[0];
const img2 = (src.match(/var ANS_IMG_RE =.*/) || [''])[0];
const chart = src.slice(src.indexOf('var CHART_PALETTE ='), src.indexOf('/* 逐行判定层级'));
const deps = [esc, img1, img2,
  'function ansImgTag(a,b){return ""}', 'function strip_dsml(s){return s}',
  'function chartDetect(){return null}', chart,
  extractFn('function ansPlainText(s){'), extractFn('function ansInline(s){'),
  extractFn('function normalizeAnswerMarkdown(raw){'),
  extractFn('function formatAnswer(raw){')].join('\n');

const fmt = new Function(deps + '\nreturn formatAnswer;')();
const sample = [
  '**本轮已取得成都市、绵阳市的工坊数据。甘孜州、阿坝州、凉山州三州工坊数为 0，其余 16 个市州本轮未取得数据。**',
  '',
  '一、工坊数量与类别分布（已取得部分）',
  '',
  '|---:|---:|---|---:|',
  '',
  '| 成都市 | 58 | 40 | 41 | 2 | 非遗工坊统计（工坊数+门类图谱） |',
  '| 绵阳市 | 47 | 38 | 3 | 1 | 非遗工坊统计（工坊数+门类图谱） |',
  '',
  '已取得数据的两个市州，工坊类别高度集中在传统技艺。## 二、成都市工坊的结构明细',
  '',
  '| 关联项目 | 国家级（5）| 工艺经营类别汇总 |',
  '| 关联项目 | 省级（15）| 同上 |',
].join('\n');
const out = fmt(sample);
const tbodyAll = [...out.matchAll(/<tbody>([\s\S]*?)<\/tbody>/g)].map(m => m[1]);

check('T2 两张表都渲染成 <table>', (out.match(/<table /g) || []).length === 2,
  '实际 ' + (out.match(/<table /g) || []).length + ' 张');
check('T2 无表头表格数据行齐全（2 行）', tbodyAll[0] && (tbodyAll[0].match(/<tr>/g) || []).length === 2,
  tbodyAll[0] ? String((tbodyAll[0].match(/<tr>/g) || []).length) : '无 tbody');
check('T3 无分隔行表格也渲染（数据 ≥1 行）', tbodyAll[1] && (tbodyAll[1].match(/<tr>/g) || []).length >= 1);
check('T4 超长加粗渲染成 <b>', out.includes('<b>本轮已取得'));
check('T4 无裸星号', !out.includes('**本轮'));
check('T5 粘句尾标题渲染成 ans-h（2 个）', (out.match(/ans-h/g) || []).length === 2,
  '实际 ' + (out.match(/ans-h/g) || []).length + ' 个');
check('T5 裸 ## 已消失', !/。## 二、/.test(out));
check('T2+T3 全块无裸 pipe 段落', !out.includes('<div>| '));
check('内容一字未改（成都/绵阳/58/47 仍在）',
  ['成都市', '绵阳市', '58', '47', '非遗工坊统计'].every(s => out.includes(s)));

console.log('\n=== T7 标准 markdown 不被改坏 ===');
const standard = [
  '| 层级 | 数量 | 备注 |',
  '| --- | ---: | :---: |',
  '| 国家级 | 2 | 官方 |',
  '| 省级 | 63 | 纳统 |',
].join('\n');
const out2 = fmt(standard);
check('T7 标准表格仍渲染', out2.includes('<table '));
check('T7 表头未被插入空行', !/<thead><tr><th[^>]*><\/th>/.test(out2));
check('T7 数据行数正确（2）', (out2.match(/<tr>/g) || []).length === 3,  // 1 表头 + 2 数据
  '实际 ' + (out2.match(/<tr>/g) || []).length);

console.log('\n=== T8 手机端宽表免横滑 ===');
const wideSource = [
  '| **维度层级** | [数量](https://example.com/a) | 数据来源 | 备注 |',
  '| --- | ---: | --- | --- |',
  '| 国家级 | 2 | 官方名录 | 已官宣 |',
  '| 省级 | 63 | 省文旅厅 | 纳统 |',
].join('\n');
const outWide = fmt(wideSource);
check('T8 4 列宽表标记 ans-table-wide', outWide.includes('class="ans-table ans-table-wide"'),
  (outWide.match(/<table[^>]*>/g) || []).join(' '));
check('T8 每个数据单元格都带 data-label', (outWide.match(/data-label="/g) || []).length === 8,
  '实际 ' + (outWide.match(/data-label="/g) || []).length);
check('T8 列名剥掉 Markdown 标记',
  outWide.includes('data-label="维度层级"') && outWide.includes('data-label="数量"'),
  outWide.slice(0, 500));
check('T8 单元格内容包在 ans-td', (outWide.match(/class="ans-td"/g) || []).length === 8);
check('T8 3 列窄表不误判为宽表', !out2.includes('ans-table-wide'));
check('T8 只有表头的空表渲染成人话而非空方块', (() => {
  const half = fmt(['保护区名单', '', '| 保护区名称 | 级别 |', '| --- | --- |', '', '汇总口径'].join('\n'));
  return half.includes('ans-empty-table') && !half.includes('<thead>');
})());
check('T8 行首 ## 不产生裸 #', !outWide.includes('<div>#</div>'));
check('T8 Markdown 链接渲染成 a 标签',
  outWide.includes('class="ans-link"') && outWide.includes('>数量</a>'),
  outWide.slice(0, 400));
check('T8 CSS 窄屏容器不横滑', /\.ans \.ans-table-wrap\{overflow-x:visible\}/.test(src));
check('T8 CSS 卡片式用 data-label 显示列名',
  /\.ans \.ans-table-wide tbody td::before\{[\s\S]*?content:attr\(data-label\)/.test(src));
check('T8 CSS 宽表视觉隐藏表头', /\.ans \.ans-table-wide thead\{[\s\S]*?clip:rect\(0 0 0 0\)/.test(src));

console.log('\n=== T6 流式实时排版 ===');
const oaDelta = extractFn('onDelta: function(t){');
check('流式 onDelta 用 formatAnswer（第三参 true）', !!oaDelta && /setAnswerContent\(tx, text, true\)/.test(oaDelta));
check('流式 onDelta 有 rAF 节流', !!oaDelta && /requestAnimationFrame/.test(oaDelta));

console.log('\n=== 结果：' + pass + ' 通过 / ' + fail + ' 失败 ===');
process.exit(fail === 0 ? 0 : 1);
