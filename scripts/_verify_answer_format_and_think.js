// 本轮三项改动的行为级验证（2026-12-06）
//   ① 「回答思路」组件已删除：thinkPlanHtml / thinkToWait / thinkToError / thinkSetModel
//      四个函数不存在，且生成入口不再拼思路块；
//   ② 「思考过程」链路完好：thinkLiveEnsure / thinkLiveAppend / thinkLiveDone 仍在，
//      且 onThink 仍接 think.delta；
//   ③ 排版 CSS：字号/行高/间距/加粗符合要求，桌面端放大加粗、手机端间距。
// 手法：直接读构建产物 user-client/index.html（与生产镜像 COPY 的是同一份），
// 抽取真实函数体用 new Function 执行，避免「只 grep 字符串」的假通过。
const fs = require('fs');
const path = require('path');

const htmlPath = path.resolve(__dirname, '../user-client/index.html');
const src = fs.readFileSync(htmlPath, 'utf8');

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

console.log('=== ① 「回答思路」组件已删除 ===');
// 函数定义必须不存在（注意：注释里提到名字不算，必须是 function 声明）
check('thinkPlanHtml 函数已删除', !/function\s+thinkPlanHtml\s*\(/.test(src));
check('thinkToWait 函数已删除',   !/function\s+thinkToWait\s*\(/.test(src));
check('thinkToError 函数已删除',  !/function\s+thinkToError\s*\(/.test(src));
check('thinkSetModel 函数已删除', !/function\s+thinkSetModel\s*\(/.test(src));
// 调用点必须不存在（排除注释行）
const codeOnly = src.split('\n')
  .filter(l => !/^\s*(\/\*|\*|\/\/)/.test(l))
  .join('\n');
check('无 thinkPlanHtml 调用', !/thinkPlanHtml\s*\(/.test(codeOnly));
check('无 thinkToWait 调用',   !/thinkToWait\s*\(/.test(codeOnly));
check('无 thinkToError 调用',  !/thinkToError\s*\(/.test(codeOnly));
check('无 thinkSetModel 调用', !/thinkSetModel\s*\(/.test(codeOnly));
// 用户可见的三行思路文案不得再出现
check('无「理解角度」生成代码', !/理解角度：/.test(codeOnly));
check('无「关注信息」生成代码', !/关注信息：/.test(codeOnly));
check('无「执行路径」生成代码', !/执行路径：/.test(codeOnly));
// 遗留 CSS 已清
check('无 .think-row CSS',   !/\.think-row\s*\{/.test(src));
check('无 .think-warn CSS',  !/\.think-warn\s*\{/.test(src));
check('无 .think-err CSS',   !/\.think-err\s*\{/.test(src));
// 用户可见 title 不再提「回答思路」
check('title 不再提「保留回答思路」', !/title="[^"]*回答思路/.test(src));

console.log('\n=== ② 「思考过程」链路完好 ===');
check('thinkLiveEnsure 存在',  /function\s+thinkLiveEnsure\s*\(/.test(src));
check('thinkLiveAppend 存在',  /function\s+thinkLiveAppend\s*\(/.test(src));
check('thinkLiveDone 存在',    /function\s+thinkLiveDone\s*\(/.test(src));
check('think.delta 仍被解析',  /ev\.event === 'think\.delta'/.test(src));
// 两形态 onThink 都要接到 thinkLiveAppend
const onThinkHits = (codeOnly.match(/onThink\s*:\s*function\s*\(\s*t\s*\)\s*\{\s*if\(thinkEnabled\(\)\)\s*thinkLiveAppend/g) || []).length
  + (codeOnly.match(/onThink\s*:\s*t\s*=>\s*\{\s*if\(thinkEnabled\(\)\)\s*thinkLiveAppend/g) || []).length;
check('两形态 onThink 均接 thinkLiveAppend（2 处）', onThinkHits === 2, '实际 ' + onThinkHits + ' 处');
// 思考过程块仍以「思考过程」为标题
check('思考过程块标题存在', /思考过程/.test(src));

// 行为级：thinkLiveEnsure 真的能挂出 details 块（用最小 DOM 桩执行真实函数体）
(function behaviorThink() {
  const ensureSrc = extractFn('function thinkLiveEnsure(host){');
  const appendSrc = extractFn('function thinkLiveAppend(host, piece){');
  if (!ensureSrc || !appendSrc) { check('thinkLiveEnsure/Append 可抽取', false); return; }
  // 极简 DOM 桩：只实现这两个函数用到的 API
  function mkEl(tag) {
    const el = { tagName: tag, _html: '', children: [], _attrs: {}, style: {},
      textContent: '',   // 真实 DOM 初始为空串；桩也必须如此，否则 += 会拼出 "undefined"
      classList: { add(){}, remove(){} },
      setAttribute(k, v) { this._attrs[k] = v; },
      removeAttribute(k) { delete this._attrs[k]; },
      appendChild(c) { this.children.push(c); return c; },
      insertBefore(c) { this.children.unshift(c); return c; },
      get firstChild() { return this.children[0] || null; } };
    Object.defineProperty(el, 'innerHTML', {
      get() { return this._html; },
      set(v) { this._html = v; // 解析出 summary/.think-body 两个子节点供 querySelector 用
        this.children = [];
        if (/<summary/.test(v)) this.children.push(mkEl('summary'), mkEl('div'));
        if (/class="think-body"/.test(v)) this.children.push(Object.assign(mkEl('div'), { _cls: 'think-body' })); } });
    el.querySelector = function (sel) {
      if (sel === '[data-think-live]') return this.children.find(c => c._attrs['data-think-live']) || null;
      if (sel === '.think-body') return this.children.find(c => c._cls === 'think-body') || null;
      if (sel === '.think-dots') return this.children.find(c => c._cls === 'think-dots') || null;
      return null;
    };
    return el;
  }
  const document = { createElement: mkEl, getElementById: function() { return null; } };
  const host = mkEl('div');
  let appended = '';
  const fn = new Function('document', 'host', 'thinkLiveEnsure', 'thinkLiveAppend',
    ensureSrc + '\n' + appendSrc + '\nreturn {thinkLiveEnsure, thinkLiveAppend};');
  const api = fn(document, host, null, null);
  const el = api.thinkLiveEnsure(host);
  check('thinkLiveEnsure 挂出思考过程块', !!el && el.tagName === 'details' && el._attrs['data-think-live'] === '1');
  check('思考过程块默认展开（open）', el && 'open' in el._attrs);
  const body = el.children.find(c => c._cls === 'think-body');
  check('思考过程块含 .think-body', !!body);
  if (body) {
    // 逐字追加：三次 append 后正文应等于三段拼接
    api.thinkLiveAppend(host, '甲');
    api.thinkLiveAppend(host, '乙');
    api.thinkLiveAppend(host, '丙');
    check('thinkLiveAppend 逐字累加（甲乙丙）', body.textContent === '甲乙丙', '实际 ' + body.textContent);
  }
})();

console.log('\n=== ③ 排版 CSS ===');
function ruleOf(sel) {
  // 取主样式区里「独占一行的该选择器 { ... }」的声明文本。
  // ★ 三个坑（都实测踩过）：
  //   ① 不能用 indexOf 找最后一个：@media 里同名选择器是断点覆盖值，不是基准值；
  //   ② 不能用 indexOf 找第一个：合并规则 `.ans .ans-table th,\n .ans .ans-table td{`
  //      会先命中，而它不含 color；
  //   ③ 因此改为「行首精确匹配」——只有以该选择器开头的行才是它的专属规则，
  //      合并规则里它是接在逗号后的续行，行首不是它。
  const styleEnd = src.indexOf('</style>');
  const lines = src.slice(0, styleEnd).split('\n');
  for (let i = 0; i < lines.length; i++) {
    if (!lines[i].trim().startsWith(sel)) continue;
    // 从该行起攒到配平的 }
    let depth = 0, buf = '';
    for (let j = i; j < lines.length; j++) {
      for (const ch of lines[j]) {
        if (ch === '{') depth++;
        else if (ch === '}') { depth--; if (depth === 0) return buf; }
        if (depth > 0 && ch !== '{') buf += ch;
      }
      buf += '\n';
    }
  }
  return null;
}
function num(decl, prop) {
  if (!decl) return NaN;
  const m = decl.match(new RegExp(prop + '\\s*:\\s*([0-9.]+)'));
  return m ? parseFloat(m[1]) : NaN;
}
const base = ruleOf('.bubble.ans{');
check('基础字号 ≥ 14px', num(base, 'font-size') >= 14, '实际 ' + num(base, 'font-size'));
check('基础行高 ≥ 1.8', num(base, 'line-height') >= 1.8, '实际 ' + num(base, 'line-height'));
// ★ 选择器是 `.ans .tx>div` 而非 `.ans>div`：.ans 挂在气泡上、正文在 .tx 里，
//   用 `.ans>div` 只选中 .tx 自己（margin 恒 0）—— 截图验收时由 DOM 结构核对发现。
const ansDiv = ruleOf('.ans .tx>div{');
check('段落间距 ≥ 9px', num(ansDiv, 'margin') >= 9, '实际 ' + (ansDiv || '').trim());
check('段落间距选择器为 .ans .tx>div（不能是 .ans>div）',
  /\.ans \.tx>div\{margin:9px 0\}/.test(src.slice(0, src.indexOf('</style>'))));
const ansH = ruleOf('.ans .ans-h{');
check('小节标题加粗 800', /font-weight:\s*800/.test(ansH || ''));
check('小节标题带左侧色条', /border-left:\s*4px solid var\(--blue\)/.test(ansH || ''));
check('小节标题有底色渐变', /linear-gradient/.test(ansH || ''));
const ansLi = ruleOf('.ans .ans-li{');
check('列表项间距 ≥ 6px', num(ansLi, 'margin') >= 6, '实际 ' + num(ansLi, 'margin'));
const ansB = ruleOf('.ans b{');
check('正文加粗 800', /font-weight:\s*800/.test(ansB || ''));
const ansKey = ruleOf('.ans .ans-key{');
check('数字高亮用蓝色', /color:\s*var\(--blue\)/.test(ansKey || ''));
// ★ td 的 color 声明在单行规则 `.ans .ans-table td{color:var(--text)}` 里（427 行），
//   而行首匹配会先命中 `th,\n td{...}` 合并规则的续行（420 行，不含 color）。
//   故这里直接检查「主样式区里存在这条单行 td 规则」，而不是走 ruleOf。
const styleEnd = src.indexOf('</style>');
const tdColorRule = /\.ans \.ans-table td\{color:var\(--text\)\}/.test(src.slice(0, styleEnd));
check('表格正文用 --text（不再灰）', tdColorRule);
// 桌面端放大加粗
const desk = src.slice(src.indexOf('@media (min-width: 1024px)'), src.indexOf('@media (max-width: 719px)'));
check('桌面端字号放大（15.5px）', /font-size:15\.5px/.test(desk));
check('桌面端加粗 800', /font-weight:800/.test(desk));
// 手机端间距
const mob = src.slice(src.indexOf('@media (max-width: 719px)'), src.indexOf('/* ---------- 8. 会话'));
check('手机端有独立间距规则', /margin:10px 0/.test(mob) && /margin:18px 0 9px/.test(mob));

console.log('\n=== 结果：' + pass + ' 通过 / ' + fail + ' 失败 ===');
process.exit(fail === 0 ? 0 : 1);
