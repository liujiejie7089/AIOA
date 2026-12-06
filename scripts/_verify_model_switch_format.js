// 切换模型后回答格式混乱的回归验证（2026-12-06）
//
// ★ 根因：`.tx` 里除正文外还挂着**思考过程块**（details[data-think-live]）。
//   旧代码多处直接 `tx.textContent = 文本` —— textContent 是**整体替换**所有子节点，
//   于是思考过程块被一并抹掉，且写进去的是未排版的裸 markdown（## / | / ** 全变符号）。
//   用户观感就是「切换模型后回答格式混乱」。
//
// 判据：
//   M1 正文写入收口到 setAnswerContent，全文件无裸 `tx.textContent =` 赋值
//   M2 写入纯文本（流式）后思考过程块仍在
//   M3 写入排版（收口）后思考过程块仍在，且正文走 formatAnswer
//   M4 反复写入不产生第二个 .ans-body（容器唯一，避免重复正文）
//   M5 思考过程块始终在正文之上（DOM 顺序）
//   M6 OA 形态 onDelta 有 `ans` 守卫（否则暂停帧排版后会被后续 delta 打回裸符号）
//   M7 切换模型「下一次提问才生效」：createRun 在发请求时才读 state.modelKey，
//      oaPickModel 只改 state、不触碰进行中的流
// 手法同 _verify_answer_format_and_think.js：读真实源码 + new Function 执行真实函数体。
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

// 去掉注释后的代码，避免把注释里的反例当成真代码。
// ★ 必须处理**块注释的续行**：块注释中间那些行既不以 /* 也不以 // 开头，
//   只按行首过滤会把注释里写的反例（`tx.textContent = 文本`）当成真代码 —— 实测踩过。
const codeOnly = src
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/^\s*\/\/.*$/gm, '');

console.log('=== M1 正文写入已收口 ===');
// 裸赋值会抹掉思考过程块 —— 必须为 0 处
const bareAssign = (codeOnly.match(/tx\.textContent\s*=[^=]/g) || []).length
  + (codeOnly.match(/tx\.innerHTML\s*=[^=]/g) || []).length;
check('无裸 tx.textContent / tx.innerHTML 赋值', bareAssign === 0, bareAssign + ' 处');
check('setAnswerContent 已定义', /function\s+setAnswerContent\s*\(/.test(src));
check('ensureAnsBody 已定义', /function\s+ensureAnsBody\s*\(/.test(src));
const callCount = (codeOnly.match(/setAnswerContent\s*\(/g) || []).length;
check('setAnswerContent 调用点 ≥ 10 处（两形态全收口）', callCount >= 10, '实际 ' + callCount + ' 处');

console.log('\n=== M2–M5 写入行为（真实函数体 + DOM 桩）===');
(function behavior() {
  const ensureSrc = extractFn('function ensureAnsBody(tx){');
  const setSrc = extractFn('function setAnswerContent(tx, text, html){');
  if (!ensureSrc || !setSrc) { check('函数可抽取', false); return; }

  function mkEl(tag) {
    const el = { tagName: tag, children: [], _attrs: {}, textContent: '', _html: '', style: {},
      className: '',
      setAttribute(k, v) { this._attrs[k] = v; },
      appendChild(c) { this.children.push(c); return c; },
      insertBefore(c) { this.children.unshift(c); return c; },
      get firstChild() { return this.children[0] || null; } };
    Object.defineProperty(el, 'innerHTML', {
      get() { return this._html; },
      set(v) { this._html = v; this.textContent = v.replace(/<[^>]*>/g, ''); } });
    el.querySelector = function (sel) {
      if (sel === ':scope > .ans-body') return this.children.find(c => c.className === 'ans-body') || null;
      if (sel === '[data-think-live]') return this.children.find(c => c._attrs['data-think-live']) || null;
      return null;
    };
    el.querySelectorAll = function (sel) {
      if (sel === '.ans-body') return this.children.filter(c => c.className === 'ans-body');
      return [];
    };
    return el;
  }
  const document = { createElement: mkEl };
  const formatAnswer = s => '<div>已排版：' + s + '</div>';

  const tx = mkEl('div');
  // 预置一个思考过程块（真实链路里由 thinkLiveEnsure 挂上）
  const think = mkEl('details');
  think.className = 'think think-live';
  think.setAttribute('data-think-live', '1');
  tx.appendChild(think);

  const api = new Function('document', 'formatAnswer',
    ensureSrc + '\n' + setSrc + '\nreturn {ensureAnsBody, setAnswerContent};')(document, formatAnswer);

  // M2 纯文本态
  api.setAnswerContent(tx, '流式裸文本', false);
  check('M2 流式写入后思考过程块仍在',
    tx.children.some(c => c._attrs['data-think-live'] === '1'));
  check('M2 流式写入的是纯文本',
    tx.querySelector(':scope > .ans-body').textContent === '流式裸文本');

  // M3 排版态
  api.setAnswerContent(tx, '## 标题', true);
  check('M3 排版写入后思考过程块仍在',
    tx.children.some(c => c._attrs['data-think-live'] === '1'));
  check('M3 排版写入走 formatAnswer',
    tx.querySelector(':scope > .ans-body').innerHTML.indexOf('已排版：') >= 0);

  // M4 反复写入容器唯一
  api.setAnswerContent(tx, '第二次', false);
  api.setAnswerContent(tx, '第三次', true);
  check('M4 反复写入正文容器唯一（无重复正文）',
    tx.querySelectorAll('.ans-body').length === 1,
    '实际 ' + tx.querySelectorAll('.ans-body').length + ' 个');
  check('M4 最后一次写入生效',
    tx.querySelector(':scope > .ans-body').innerHTML.indexOf('第三次') >= 0);

  // M5 DOM 顺序：思考块在正文之前
  const idxThink = tx.children.findIndex(c => c._attrs['data-think-live'] === '1');
  const idxBody = tx.children.findIndex(c => c.className === 'ans-body');
  check('M5 思考过程块在正文之上', idxThink >= 0 && idxBody > idxThink,
    'think=' + idxThink + ' body=' + idxBody);
})();

console.log('\n=== M6 流式实时排版（两形态都用 formatAnswer + rAF 节流）===');
// 2026-12-06 二次优化：流式阶段也排版，用户不再盯裸 markdown。
// ★ 不能再有 `ans` 守卫：暂停帧已加 ans 类，守卫会拦住续跑 delta 的更新（旧缺陷）。
const oaDelta = extractFn('onDelta: function(t){');
const classicDelta = (() => {
  const i = codeOnly.indexOf('onDelta: t => {');
  if (i < 0) return null;
  const o = codeOnly.indexOf('{', i);
  let d = 0, rest = '';
  for (let j = o; j < codeOnly.length; j++) {
    const c = codeOnly[j];
    if (c === '{') d++;
    else if (c === '}') { d--; if (d === 0) { rest += '}'; break; } }
    rest += c;
  }
  return codeOnly.slice(i, o) + rest;
})();
check('OA 形态 onDelta 走实时排版', !!oaDelta && /setAnswerContent\(tx, text, true\)/.test(oaDelta));
check('OA 形态 onDelta 有 rAF 节流', !!oaDelta && /requestAnimationFrame/.test(oaDelta));
check('OA 形态 onDelta 无 ans 守卫（否则续跑 delta 被拦）',
  !!oaDelta && !/classList\.contains\('ans'\)/.test(oaDelta));
check('经典形态 onDelta 走实时排版', !!classicDelta && /setAnswerContent\(tx, text, true\)/.test(classicDelta));
check('经典形态 onDelta 有 rAF 节流', !!classicDelta && /requestAnimationFrame/.test(classicDelta));
check('经典形态 onDelta 无 ans 守卫',
  !!classicDelta && !/classList\.contains\('ans'\)/.test(classicDelta));

console.log('\n=== M7 切换模型「下一次提问才生效」 ===');
// createRun 必须在**发请求时**读 state.modelKey（不是提前缓存）
const createRunSrc = extractFn('createRun(convId,text,context,attachments){');
check('createRun 在函数体内读 state.modelKey',
  !!createRunSrc && /state\.modelKey/.test(createRunSrc));
// oaPickModel 只能改 state，不得触碰进行中的流/气泡
const pickSrc = extractFn('function oaPickModel(key, label){');
check('oaPickModel 只改 state，不触碰气泡/流',
  !!pickSrc && !/bubble|\.tx|controller|abort/i.test(pickSrc),
  pickSrc ? pickSrc.slice(0, 80) : '未找到');
check('oaPickModel 不重置或重渲染历史回答',
  !!pickSrc && !/formatAnswer|innerHTML|loadHistory|renderOa/i.test(pickSrc));

console.log('\n=== 结果：' + pass + ' 通过 / ' + fail + ' 失败 ===');
process.exit(fail === 0 ? 0 : 1);
