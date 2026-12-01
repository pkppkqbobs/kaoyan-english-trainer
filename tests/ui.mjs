import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

// Small DOM harness: exercise the real browser script without adding runtime dependencies.
const storage = {};
Object.defineProperties(storage, {
  getItem: {value(key) { return this[key] ?? null; }},
  setItem: {value(key, value) { this[key] = value; }},
  removeItem: {value(key) { delete this[key]; }}
});
const sessionStore = {
  items: {},
  getItem(key) { return this.items[key] ?? null; },
  setItem(key, value) { this.items[key] = value; },
  removeItem(key) { delete this.items[key]; }
};
const fields = ['trans', 'structure', 'other', 'meaning', 'rest'];
const question = (id, family) => ({id, family, context_id: id, target: family, q: 'Question about ' + id,
  o: ['choice one', 'choice two', 'choice three', 'choice four'], a: 0,
  exp: Object.fromEntries(fields.map(k => [k, id + ': ' + k]))});
const data = {date: '2026-09-29', repo: 'pkppkqbobs/kaoyan-english-trainer',
  questions: Array.from({length: 8}, (_, i) => question('main-' + i, 'family-' + i)), retry: {}};
data.questions.forEach(q => { data.retry[q.family] = [question('retry-' + q.family, q.family)]; });
const dailyQuestionsForAuto = structuredClone(data.questions);
const dailyRetryForAuto = structuredClone(data.retry);
const originalFirst = data.questions[0];
const paragraphReferences = '; 段B位于段C之前。attribute A to B';
originalFirst.exp.rest = 'A alpha; B beta; C gamma; D delta' + paragraphReferences;
originalFirst.diag = {1: 'diagnostic for choice two; 段B位于段C之前', 2: 'diagnostic for choice three', 3: 'diagnostic for choice four'};
const source = fs.readFileSync('web/review.js', 'utf8');
let nodes, opened, clock, pageEvents, documentEvents, simulatedDay, clipboardImpl = null, copiedBeforeOpen = false;
const mockPayloads = new Map(), fetchRequests = [];
let presentationFetchOverride = null;
const githubIssues = [];
let githubIssueCreates = 0, githubPostedBody = '';
let githubApiOverride = null, apiTimers = null;
function storeGitHubIssue(options) {
  githubIssueCreates++;
  const payload = JSON.parse(options.body);
  githubPostedBody = payload.body;
  const issue = {number:300+githubIssueCreates, title:payload.title, body:payload.body,
    user:{login:'pkppkqbobs'},
    html_url:'https://github.com/pkppkqbobs/kaoyan-english-trainer/issues/'+(300+githubIssueCreates)};
  githubIssues.push(issue);
  return issue;
}
class FixtureDate extends Date {
  constructor(...args) { super(...(args.length ? args : [FixtureDate.now()])); }
  static now() { return Date.parse((simulatedDay || data.date) + 'T12:00:00+08:00'); }
}
class Element {
  constructor(tag = 'div') {
    this.tag = tag; this.children = []; this.listeners = {}; this._text = ''; this.disabled = false; this.style = {};
    const classes = new Set();
    this.classList = {add: x => classes.add(x), remove: x => classes.delete(x), contains: x => classes.has(x)};
  }
  set textContent(text) { this._text = String(text); this.children = []; }
  get textContent() { return this._text + this.children.map(x => x.textContent).join('\n'); }
  set innerHTML(markup) {
    this.children = []; this._text = '';
    for (const match of markup.matchAll(/id="([^"]+)"/g)) {
      const child = new Element(); nodes[match[1]] = child; this.children.push(child);
    }
  }
  appendChild(child) { this.children.push(child); return child; }
  addEventListener(type, handler) { this.listeners[type] = handler; }
  click() { if (!this.disabled) (this.onclick || this.listeners.click)?.(); }
}
function boot() {
  nodes = {}; nodes.app = new Element(); opened = '';
  clock = 0; pageEvents = {}; documentEvents = {};
  const document = {hidden: false, getElementById: id => nodes[id], createElement: tag => new Element(tag),
    createTextNode(value) { const node = new Element('text'); node.textContent = value; return node; },
    addEventListener(type, handler) { documentEvents[type] = handler; }};
  const context = {window: {REVIEW_DATA: data,
    navigator: clipboardImpl ? {clipboard: {writeText(value) {
      copiedBeforeOpen = opened === '';
      return clipboardImpl(value);
    }}} : undefined,
    open: url => { opened = url; },
    sessionStorage: sessionStore,
    addEventListener(type, handler) { pageEvents[type] = handler; }}, document, localStorage: storage,
    performance: {now: () => ++clock}, Math, Date: FixtureDate, Intl, JSON, Blob, URL, AbortController, console,
    setTimeout: (...args) => apiTimers ? apiTimers.set(...args) : setTimeout(...args),
    clearTimeout: id => apiTimers ? apiTimers.clear(id) : clearTimeout(id),
    fetch: async (path, options={}) => {
      fetchRequests.push(path);
      if (path === './data/question-presentations.json' && presentationFetchOverride) return presentationFetchOverride(path, options);
      if (path.startsWith('https://api.github.com') && githubApiOverride) {
        const overridden = await githubApiOverride(path, options);
        if (overridden !== undefined) return overridden;
      }
      const repoRoot = 'https://api.github.com/repos/pkppkqbobs/kaoyan-english-trainer/issues';
      if (path === 'https://api.github.com/user') {
        assert.ok(options.headers.Authorization.startsWith('Bearer github_pat_'));
        return {ok:true,status:200,json:async()=>({login:'pkppkqbobs'})};
      }
      if (path.startsWith(repoRoot + '?')) {
        return {ok:true,status:200,json:async()=>structuredClone(githubIssues)};
      }
      if (path.startsWith(repoRoot + '/') && options.method !== 'POST') {
        const id = Number(path.split('/').at(-1));
        const found = githubIssues.find(i=>i.number===id);
        return {ok:!!found,status:found?200:404,json:async()=>structuredClone(found)};
      }
      if (path === repoRoot && options.method === 'POST') {
        const issue = storeGitHubIssue(options);
        return {ok:true,status:201,json:async()=>structuredClone(issue)};
      }
      return {ok: mockPayloads.has(path), json: async () => structuredClone(mockPayloads.get(path))};
    }};
  vm.runInNewContext(source, context, {timeout: 2000});
}
function allButtons(element = nodes.body) {
  return [element, ...element.children.flatMap(child => allButtons(child))].filter(x => x.tag === 'button');
}
function clickText(text) {
  const b = allButtons().find(x => x.textContent === text);
  assert.ok(b, 'Missing button: ' + text); b.click();
}
function snapshot() { return JSON.parse(storage[(data.storagePrefix || 'kaoyan.daily.v3.') + (data.storageId || data.date)]); }
function run() { const s = snapshot(); return s.runs[s.current]; }
function answer(correct) {
  const r = run(), q = r.queue[r.index];
  const pick = correct ? q.a : (q.a + 1) % 4;
  const b = allButtons().find(x => x.className === 'choice' && x.textContent.startsWith('ABCD'[pick] + '.'));
  assert.ok(b); b.click();
}
boot();
assert.ok(!nodes.body.textContent.includes('1.【整句翻译】'), 'Answers must initially be hidden');
assert.equal(run().queue.length, 8);
run().queue.forEach((q, i) => {
  assert.deepEqual([...q.o].sort(), [...data.questions[i].o].sort());
  assert.equal(q.o[q.a], data.questions[i].o[data.questions[i].a]);
});
clock += 20000; pageEvents.pagehide();
const checkpointTime = run().timing.ms;
assert.ok(checkpointTime >= 20000);
boot(); clock += 5000;
simulatedDay = '2026-10-01';
answer(false);
assert.ok(run().answers[0].ms >= 25000, 'refresh must retain active reading time');
assert.equal(run().answers[0].answeredOn, '2026-10-01', 'old paper must record the actual answer day');
simulatedDay = undefined;
assert.ok(nodes.body.textContent.includes('1.【整句翻译】'));
const shuffledFirst = run().queue[0];
const remapped = originalFirst.o.map((_, oldIndex) => 'ABCD'[shuffledFirst.o.indexOf(originalFirst.o[oldIndex])]);
assert.equal(shuffledFirst.exp.rest, remapped.map((letter, i) => letter + ' ' + ['alpha', 'beta', 'gamma', 'delta'][i]).join('; ') + paragraphReferences,
  'option-specific explanation labels must follow the shuffled options');
for (const [oldIndex, diagnostic] of Object.entries(originalFirst.diag)) {
  const currentIndex = shuffledFirst.o.indexOf(originalFirst.o[Number(oldIndex)]);
  assert.equal(shuffledFirst.diag[currentIndex], diagnostic, 'diagnostic must follow the option, not its old index');
}
const firstWrong = run().answers[0];
assert.ok(nodes.body.textContent.includes(shuffledFirst.diag[firstWrong.pick]), 'wrong choice must display its own diagnostic');
boot();
assert.equal(run().answers[0].ok, false, 'Refresh must retain the answer');
clickText('下一题');
for (let i = 1; i < 8; i++) { answer(true); clickText(i === 7 ? '完成本轮' : '下一题'); }
assert.equal(run().answers.filter(x => x.ok).length, 7);
clickText('① 只重做错题');
assert.equal(run().kind, 'retry');
assert.equal(run().queue.length, 1);
assert.ok(run().queue[0].id.startsWith('retry-'));
assert.ok(run().queue[0].exp.trans.startsWith('retry-'), 'Retry must use its own translation');
answer(true); clickText('完成本轮');
assert.equal(snapshot().runs[0].answers[0].ok, false, 'Retry must not erase initial errors');
clickText('② 查看本轮错题与解析');
assert.ok(nodes.body.textContent.includes('Question about main-0'));
clickText('返回本轮结果');
clickText('备用提交：复制报告并打开空白 Issue');
assert.equal(new URL(opened).searchParams.has('body'), false, 'submission URL must not include a long report body');
const body = nodes.body.children.find(x => x.tag === 'textarea' && x.value.includes('<!-- review-json:v3'))?.value;
assert.ok(body, 'full structured report must remain available on page');
const report = JSON.parse(body.match(/<!-- review-json:v3\s*\n(.*?)\n-->/s)[1]);
assert.equal(report.answers.length, 8);
assert.equal(report.answers[0].ok, false);
assert.equal(report.answers[0].pick, firstWrong.pick);
assert.deepEqual(report.answers[0].optionOrder, shuffledFirst.o.map(x=>originalFirst.o.indexOf(x)));
assert.equal(report.answers[0].optionOrder[report.answers[0].expected], originalFirst.a);
assert.equal(report.retrySummary[0].correct, 1);
// A real clipboard request must occur before the new GitHub tab takes focus.
clipboardImpl = value => {
  assert.ok(value.includes('<!-- review-json:v3'));
  return Promise.resolve();
};
boot();
clickText('备用提交：复制报告并打开空白 Issue');
assert.ok(copiedBeforeOpen, 'request clipboard before window.open steals focus');
assert.equal(new URL(opened).searchParams.has('body'), false);
await new Promise(setImmediate);
clipboardImpl = null;
boot();
clickText('备用提交：复制报告并打开空白 Issue');
assert.equal(new URL(opened).searchParams.has('body'), false, 'fallback issue URL must not carry a long body query');
assert.ok(nodes.body.children.some(x => x.tag === 'textarea' && x.value.includes('<!-- review-json:v3')),
  'fallback must expose the full structured report when clipboard is unavailable');
clickText('③ 全部重做');
assert.equal(snapshot().runs.length, 3, 'All-redo must archive previous runs');
assert.equal(run().answers.length, 0);
boot();
assert.equal(snapshot().runs.length, 3);
nodes.historyBtn.click();
assert.ok(nodes.body.textContent.includes('本地历史'));
const dailyKey = 'kaoyan.daily.v3.' + data.date;
const dailySnapshot = storage[dailyKey];
data.storagePrefix = 'kaoyan.passage.v1.';
data.storageId = '2026-09-30-executive-moves';
boot();
assert.ok(storage['kaoyan.passage.v1.2026-09-30-executive-moves'], 'Passage drill must use its own storage namespace');
assert.equal(storage[dailyKey], dailySnapshot, 'Passage drill must not overwrite daily progress');
const passageKey = data.storagePrefix + data.storageId;
const passageSnapshot = storage[passageKey];
const text3 = JSON.parse(fs.readFileSync('data/article-reviews/2026-10-03-2011-text3.json', 'utf8'));
const text4 = JSON.parse(fs.readFileSync('data/article-review.json', 'utf8'));
Object.assign(data, text3);
boot();
answer(true);
const text3Key = data.storagePrefix + data.storageId;
const text3Snapshot = storage[text3Key];
Object.assign(data, text4);
boot();
assert.equal(run().answers.length, 0, 'Text 4 must not restore Text 3 answers');
answer(false);
const articleFirst = run().answers[0];
boot();
assert.deepEqual(run().answers[0], articleFirst, 'Article refresh must retain first choice and shuffled key');
clickText('下一题');
answer(true);
clickText('标记：仍没看懂 / 猜对');
clickText('下一题');
for (let i = 2; i < 8; i++) { answer(true); clickText(i === 7 ? '完成本轮' : '下一题'); }
clickText('① 只重做错题');
assert.equal(run().kind, 'retry');
answer(true); clickText('完成本轮');
assert.equal(snapshot().runs[0].answers[0].ok, false, 'Article retry must preserve the initial error');
clickText('备用提交：复制报告并打开空白 Issue');
assert.equal(new URL(opened).searchParams.has('body'), false, 'article submission must use the short URL');
const articleBody = nodes.body.children.find(x => x.tag === 'textarea' && x.value.includes('<!-- review-json:v3'))?.value;
assert.ok(articleBody, 'full article report must be available for manual paste');
const articleReport = JSON.parse(articleBody.match(/<!-- review-json:v3\s*\n(.*?)\n-->/s)[1]);
assert.equal(articleReport.answers[0].pick, articleFirst.pick);
assert.equal(articleReport.answers[0].expected, articleFirst.expected);
assert.equal(articleReport.answers[0].ok, false);
assert.equal(articleReport.answers[1].uncertain, true);
assert.equal(articleReport.retrySummary[0].correct, 1);
assert.equal(articleReport.answers.length, 8, 'Retry answers are not additional main-test attempts');
assert.equal(storage[text3Key], text3Snapshot);
assert.equal(storage[dailyKey], dailySnapshot);
assert.equal(storage[passageKey], passageSnapshot);
const text4Key = data.storagePrefix + data.storageId;
const text4Snapshot = storage[text4Key];
Object.assign(data, text3); boot();
assert.equal(run().answers.length, 1, 'Archived Text 3 must resume its own progress');
assert.equal(storage[text4Key], text4Snapshot);
Object.assign(data, text4, {storageId: text4.storageId + '-test-next-round'}); boot();
assert.equal(run().answers.length, 0, 'A revised round must use a new isolated key');
assert.equal(storage[text4Key], text4Snapshot, 'New rounds must not overwrite older article rounds');
if (process.env.ARTICLE_TEST_REPORT_PATH) fs.writeFileSync(process.env.ARTICLE_TEST_REPORT_PATH, articleBody);
const damagedKey = data.storagePrefix + data.storageId + '-damaged';
data.storageId += '-damaged'; storage[damagedKey] = 'not valid JSON';
boot();
assert.equal(storage[damagedKey], 'not valid JSON', 'corrupt local records must not be replaced');
allButtons().find(b=>b.className==='choice').click();
assert.equal(storage[damagedKey], 'not valid JSON', 'temporary answers must preserve the unreadable original');
assert.ok(nodes.notice.textContent.includes('原数据已保留'));
for (const corruption of [s=>{s.current=999;}, s=>{s.runs[0].answers[0].ms='invalid';}, s=>{s.runs[0].answers[0]=null;},
  s=>{s.runs[0].answers[0].ok=false;}, s=>{s.runs[0].answers[0].qid='unrelated-question';}]) {
  const saved = JSON.parse(text3Snapshot); corruption(saved);
  const raw = JSON.stringify(saved); storage[damagedKey] = raw;
  boot();
  allButtons().find(b=>b.className==='choice').click();
  assert.equal(storage[damagedKey], raw, 'invalid stored shape must be preserved without crashing');
  nodes.historyBtn.click();
  assert.ok(nodes.body.textContent.includes('本地历史'));
  assert.equal(storage[damagedKey], raw);
}

// Old v3 records did not cache their original retry pool. Restoring one on the
// latest article page must recover its immutable source, not the new article.
const contexts = JSON.parse(fs.readFileSync('data/question-contexts.json', 'utf8')).contexts;
const oldState = JSON.parse(text3Snapshot), oldMain = oldState.runs[0];
delete oldState.retry; delete oldState.meta;
const wrongIndex = oldMain.queue.findIndex(q => !text4.retry[q.family] &&
  text3.retry[q.family]?.some(v => v.id !== q.id && contexts[v.id] !== contexts[q.id]));
assert.ok(wrongIndex >= 0, 'fixture needs an old family absent from the latest sheet');
oldMain.answers = oldMain.queue.map((q, i) => ({qid: q.id, family: q.family,
  pick: i === wrongIndex ? (q.a + 1) % 4 : q.a, expected: q.a, ok: i !== wrongIndex,
  ms: 1000, uncertain: false, answeredOn: text3.date}));
oldMain.index = oldMain.queue.length;
delete oldMain.timing;
const originalAnswers = JSON.stringify(oldMain.answers), oldQuestion = oldMain.queue[wrongIndex];
const oldSourcePath = './data/article-reviews/' + text3.storageId + '.json';
Object.assign(data, text4);
function restoreOld(state) {
  storage[text3Key] = JSON.stringify(state); boot(); nodes.historyBtn.click();
  clickText(text3.date + ' · 主测 · 7/8 · 已完成');
}
mockPayloads.set(oldSourcePath, text3);
mockPayloads.set('./data/question-contexts.json', {contexts});
restoreOld(oldState);
assert.ok(nodes.meta.textContent.includes('历史题单'));
assert.ok(!nodes.meta.textContent.includes('2012'));
const beforeRequests = fetchRequests.length;
clickText('① 只重做错题'); clickText('① 只重做错题');
await new Promise(setImmediate);
let restored = JSON.parse(storage[text3Key]);
assert.equal(restored.runs.length, 2, 'double click while fetching must create only one retry');
assert.equal(fetchRequests.slice(beforeRequests).filter(p=>p===oldSourcePath).length, 1);
const migrated = restored.runs[1].queue[0];
assert.equal(migrated.family, oldQuestion.family);
assert.notEqual(migrated.id, oldQuestion.id);
assert.notEqual(contexts[migrated.id], contexts[oldQuestion.id]);
assert.equal(JSON.stringify(restored.runs[0].answers), originalAnswers);
assert.ok(restored.retry[oldQuestion.family]);
assert.equal(restored.meta, text3.meta);
assert.ok(nodes.meta.textContent.includes('2011'));
assert.ok(!nodes.meta.textContent.includes('2012'));

// A failed fetch must preserve the first result and accurately label the fallback.
mockPayloads.delete(oldSourcePath); restoreOld(oldState);
clickText('① 只重做错题'); await new Promise(setImmediate);
restored = JSON.parse(storage[text3Key]);
assert.equal(restored.runs[1].queue[0].id, oldQuestion.id);
assert.ok(nodes.body.textContent.includes('无法取得这轮的迁移题'));
assert.equal(JSON.stringify(restored.runs[0].answers), originalAnswers);

// A response from another published sheet must not be used for this old round.
mockPayloads.set(oldSourcePath, text4); restoreOld(oldState);
clickText('① 只重做错题'); await new Promise(setImmediate);
restored = JSON.parse(storage[text3Key]);
assert.equal(restored.runs[1].queue[0].id, oldQuestion.id);
assert.equal(JSON.stringify(restored.runs[0].answers), originalAnswers);

// Different IDs in the same curated context are not fresh transfer practice.
const contextState = structuredClone(oldState);
contextState.runs[0].queue[wrongIndex].context_id = 'same-old-context';
const near = {...question('near-copy', oldQuestion.family), context_id: 'same-old-context'};
const fresh = {...question('independent-transfer', oldQuestion.family), context_id: 'different-context'};
contextState.retry = {[oldQuestion.family]: [near, fresh]};
restoreOld(contextState); clickText('① 只重做错题'); await new Promise(setImmediate);
restored = JSON.parse(storage[text3Key]);
assert.equal(restored.runs[1].queue[0].id, fresh.id);
assert.equal(JSON.stringify(restored.runs[0].answers), originalAnswers);
contextState.retry[oldQuestion.family] = [near];
restoreOld(contextState); clickText('① 只重做错题'); await new Promise(setImmediate);
restored = JSON.parse(storage[text3Key]);
assert.equal(restored.runs[1].queue[0].id, oldQuestion.id);
assert.equal(restored.runs[1].queue[0].retryOriginal, true);
assert.equal(JSON.stringify(restored.runs[0].answers), originalAnswers);
assert.equal(storage[dailyKey], dailySnapshot);
assert.equal(storage[passageKey], passageSnapshot);
assert.equal(storage[text4Key], text4Snapshot, 'historical retry must preserve the latest article');

// One-time credential setup: never include PAT in reports or answer storage.
Object.assign(data, {date:'2026-09-29',storagePrefix:'kaoyan.daily.v3.',
  storageId:'2026-09-29',questions:dailyQuestionsForAuto, retry:dailyRetryForAuto,
  repo:'pkppkqbobs/kaoyan-english-trainer'});
boot();
nodes.githubAuthBtn.click();
const authInput=nodes.body.children.find(x=>x.tag==='input' && x.type==='password');
assert.ok(authInput, 'settings must render a masked credential field');
authInput.value='github_pat_minimum_issues_test';
clickText('③ 保存授权并自动同步');
await new Promise(setImmediate);
assert.equal(storage['kaoyan.github.issue-credential.v1.pkppkqbobs/kaoyan-english-trainer'],
  'github_pat_minimum_issues_test', 'opt-in persistence is separate from the training record');
assert.equal(githubIssueCreates,0,'configuring an unfinished quiz must not invent a score');
for(let i=0;i<8;i++) { answer(true); clickText(i===7?'完成本轮':'下一题'); }
await new Promise(setImmediate);
assert.equal(githubIssueCreates,1,'completion must directly create one authenticated Issue');
assert.equal(githubIssues[0].title.startsWith('[TRAINING_RESULT]'),true);
assert.ok(githubPostedBody.includes('<!-- review-json:v3'));
assert.ok(!githubPostedBody.includes('github_pat_'),'secret must never appear in the report');
assert.ok(!JSON.stringify(snapshot()).includes('github_pat_'),'secret must not leak into learning state');
clickText('提交结果到 GitHub');
await new Promise(setImmediate);
assert.equal(githubIssueCreates,1,'repeated clicks must not create duplicate Issues');
boot();
clickText('提交结果到 GitHub');
await new Promise(setImmediate);
assert.equal(githubIssueCreates,1,'reload + retry must verify prior Issue without reposting');
const acceptedIssue = structuredClone(githubIssues[0]);
const autoKey = 'kaoyan.daily.v3.2026-09-29';
const firstState = storage[autoKey];
const receiptKey = 'kaoyan.github.issue-receipts.v1.pkppkqbobs/kaoyan-english-trainer';
const packet = body => JSON.parse(body.match(/<!-- review-json:v3\s*\n([\s\S]*?)\n-->/)[1]);
const withPacket = (issue, obj) => ({...issue,
  body:issue.body.replace(/<!-- review-json:v3\s*\n[\s\S]*?\n-->/,
    '<!-- review-json:v3\n' + JSON.stringify(obj, null, 2) + '\n-->')});
function resetSync(issues=[]) {
  storage[autoKey] = firstState;
  delete storage[receiptKey];
  githubIssues.splice(0, githubIssues.length, ...structuredClone(issues));
  githubIssueCreates = 0; githubApiOverride = null;
  boot();
}
// Author and a single complete parsed packet must match, not a title/substring.
resetSync([{...acceptedIssue, user:{login:'someone-else'}}]);
clickText('提交结果到 GitHub'); await new Promise(setImmediate);
assert.equal(githubIssueCreates,1,'a foreign Issue must not masquerade as accepted owner evidence');
assert.equal(githubIssues[1].user.login,'pkppkqbobs');
for (const badBody of [
  '<!-- review-json:v3\n{"roundId":"' + packet(acceptedIssue.body).roundId + '",\n-->',
  acceptedIssue.body + '\n<!-- review-json:v3\n{}\n-->'
]) {
  resetSync([{...acceptedIssue,body:badBody}]);
  clickText('提交结果到 GitHub'); await new Promise(setImmediate);
  assert.equal(githubIssueCreates,0,'unverifiable existing owner report must block a blind duplicate');
  assert.ok(nodes.notice.textContent.includes('无法核验'));
  assert.ok(nodes.notice.textContent.includes('未确认成功'));
  assert.equal(storage[autoKey],firstState);
}
const reordered = packet(acceptedIssue.body);
reordered.retrySummary = [{answered:1,correct:1}];
reordered.answers = reordered.answers.map(row=>Object.fromEntries(Object.entries(row).reverse()));
resetSync([withPacket(acceptedIssue,reordered)]);
clickText('提交结果到 GitHub'); await new Promise(setImmediate);
assert.equal(githubIssueCreates,0,'pretty JSON, property order and retry totals must not defeat dedup');
assert.ok(nodes.notice.textContent.includes('已核验同一轮的完整首次作答'));

// A later local annotation cannot silently claim to have edited immutable evidence.
resetSync([acceptedIssue]);
const annotated = JSON.parse(firstState);
const submittedRun = annotated.runs.find(r=>r.id===packet(acceptedIssue.body).roundId);
assert.ok(submittedRun);
submittedRun.answers[0].uncertain = !submittedRun.answers[0].uncertain;
storage[autoKey] = JSON.stringify(annotated); boot();
clickText('提交结果到 GitHub'); await new Promise(setImmediate);
assert.equal(githubIssueCreates,0);
assert.ok(nodes.notice.textContent.includes('新增本地内容尚未同步'), nodes.notice.textContent);
assert.equal(githubIssues[0].body,acceptedIssue.body,'never rewrite the original Issue');
assert.equal(snapshot().runs.find(r=>r.id===submittedRun.id).answers[0].uncertain,
  submittedRun.answers[0].uncertain,'preserve the local annotation');

// Deterministic deadlines cover fetch, a stalled response body, and a lost POST response.
for (const failure of ['list-timeout','body-timeout','post-response-lost','list-http-error']) {
  resetSync();
  let timeoutId = 0;
  const timers = new Map();
  apiTimers = {set(fn,ms) { assert.equal(ms,20000); timers.set(++timeoutId,fn); return timeoutId; },
    clear(id) { timers.delete(id); }};
  githubApiOverride = (path,options) => {
    if (failure === 'post-response-lost' && options.method === 'POST') {
      storeGitHubIssue(options); // GitHub wrote it; the browser never received confirmation.
      return new Promise(()=>{});
    }
    if (path.includes('/issues?')) {
      if (failure === 'list-timeout') return new Promise(()=>{});
      if (failure === 'body-timeout') return {ok:true,status:200,json:()=>new Promise(()=>{})};
      if (failure === 'list-http-error') return {ok:false,status:503};
    }
  };
  clickText('提交结果到 GitHub'); await new Promise(setImmediate);
  if (failure !== 'list-http-error') {
    assert.equal(timers.size,1);
    [...timers.values()][0](); await new Promise(setImmediate);
    assert.ok(nodes.notice.textContent.includes('超时'));
  }
  assert.ok(nodes.notice.textContent.includes('未确认成功'));
  assert.equal(storage[autoKey],firstState,'failed upload must preserve all first answers');
  assert.equal(timers.size,0,'all deadline handles must be cleared');
  githubApiOverride = null; apiTimers = null;
  clickText('提交结果到 GitHub'); await new Promise(setImmediate);
  assert.equal(githubIssueCreates,1,'retry must release the busy state and dedup any lost POST');
  assert.equal(githubIssues.length,1);
  assert.equal(storage[autoKey],firstState);
}
nodes.githubAuthBtn.click();
clickText('移除此浏览器中的 GitHub 授权');
assert.equal(storage['kaoyan.github.issue-credential.v1.pkppkqbobs/kaoyan-english-trainer'],undefined,
  'revocation must remove the local credential');

// Grammar targets must become actual DOM underlines, including on frozen pages
// and cached, already-shuffled runs. Public metadata never rewrites saved answers.
const markerMetadata = JSON.parse(fs.readFileSync('data/question-presentations.json', 'utf8'));
const originalMarkerDaily = JSON.parse(fs.readFileSync('data/days/2026-11-08.json', 'utf8'));
const legacyMarkedQuestion = originalMarkerDaily.questions.find(q => q.id === 'cloze-whatever-documents-registrar-p');
const markerStorageKey = 'kaoyan.daily.v3.2026-11-08';
const markerText = 'whatever documents the applicant submits before Friday';
function markerFixture(questions) {
  for (const key of Object.keys(storage)) delete storage[key];
  sessionStore.items = {}; mockPayloads.clear(); presentationFetchOverride = null;
  apiTimers = null; githubApiOverride = null;
  Object.assign(data, {date: '2026-11-08', questions: structuredClone(questions), retry: {},
    storagePrefix: 'kaoyan.daily.v3.', ignoreStale: true});
  delete data.storageId; simulatedDay = '2026-11-08';
}
const descendants = element => [element, ...element.children.flatMap(descendants)];
const underlines = () => descendants(nodes.body).filter(node => node.tag === 'u');
const choiceNodes = () => allButtons().filter(node => node.className === 'choice');
const settlePresentation = () => new Promise(resolve => setTimeout(resolve, 0));
for (const kind of ['word', 'phrase', 'clause']) {
  const q = question('explicit-' + kind, 'nested');
  q.q = 'The clerk accepts whatever papers arrive. What role does the underlined ' + kind + ' play?';
  q.prompt_marks = [{type: 'underline', text: 'whatever papers arrive', occurrence: 0}];
  markerFixture([q, ...dailyQuestionsForAuto.slice(1)]); boot();
  assert.equal(underlines().length, 1);
  assert.equal(underlines()[0].textContent, 'whatever papers arrive');
  assert.equal(underlines()[0].style.textDecorationLine, 'underline');
  assert.equal(underlines()[0].style.textDecorationThickness, '2px');
  assert.ok(choiceNodes().every(button => !button.disabled));
  const saved = storage[markerStorageKey]; boot();
  assert.equal(underlines()[0].textContent, 'whatever papers arrive');
  assert.equal(storage[markerStorageKey], saved, 'refresh must not reshuffle choices or rewrite a marked run');
}

const literalMarkup = question('literal-markup', 'nested');
literalMarkup.q = 'A label says <img src=x onerror=alert(1)>. What is the underlined phrase?';
literalMarkup.prompt_marks = [{type: 'underline', text: '<img src=x onerror=alert(1)>'}];
markerFixture([literalMarkup]); boot();
assert.equal(underlines()[0].textContent, '<img src=x onerror=alert(1)>');
assert.ok(!descendants(nodes.body).some(node => ['img', 'script'].includes(node.tag)));
const repeated = question('unicode-occurrence', 'nested');
repeated.q = '😀 time and time. What does the underlined word mean?';
repeated.prompt_marks = [{type: 'underline', text: 'time', occurrence: 1}];
markerFixture([repeated]); boot();
assert.equal(underlines()[0].textContent, 'time');
const sentenceNode = descendants(nodes.body).find(node => node.className === 'sentence');
assert.equal(sentenceNode.children[0].textContent, '😀 time and ');

markerFixture(originalMarkerDaily.questions);
mockPayloads.set('./data/question-presentations.json', markerMetadata);
const cachedQueue = structuredClone(originalMarkerDaily.questions);
// Synthetic test permutation only: display B remains the saved wrong choice,
// display D remains the saved correct choice. This is not a learner report.
cachedQueue[1].o = [legacyMarkedQuestion.o[2], legacyMarkedQuestion.o[3], legacyMarkedQuestion.o[1], legacyMarkedQuestion.o[0]];
cachedQueue[1].a = 3;
const cachedAnswers = cachedQueue.slice(0, 2).map((q, i) => ({qid: q.id, family: q.family,
  pick: i ? 1 : q.a, expected: q.a, ok: !i, ms: 12000, uncertain: false, answeredOn: '2026-11-08'}));
storage[markerStorageKey] = JSON.stringify({version: 3, date: '2026-11-08', retry: {}, current: 0,
  runs: [{id: 'cached-presentation-fixture', date: '2026-11-08', kind: 'main', queue: cachedQueue,
    answers: cachedAnswers, index: 1, createdAt: '2026-11-08T09:00:00+08:00'}]});
const originalCachedBytes = storage[markerStorageKey]; boot(); await settlePresentation();
assert.equal(underlines()[0].textContent, markerText);
assert.ok(choiceNodes()[1].classList.contains('bad'));
assert.ok(choiceNodes()[3].classList.contains('good'));
assert.ok(nodes.qualityNotice.textContent.includes('不计正式复习统计'));
assert.equal(storage[markerStorageKey], originalCachedBytes);
assert.deepEqual(choiceNodes().map(node => node.textContent), cachedQueue[1].o.map((text, i) => 'ABCD'[i] + '. ' + text));
boot(); await settlePresentation();
assert.equal(underlines()[0].textContent, markerText);
assert.equal(storage[markerStorageKey], originalCachedBytes, 'repairing a historical display must not rewrite raw answers');

// Failure, a stale prompt, ambiguous occurrences and overlaps must never invite
// the learner to guess the missing target or create a new scored answer.
const invalidMarkerCases = [structuredClone(legacyMarkedQuestion), structuredClone(repeated), structuredClone(repeated)];
delete invalidMarkerCases[1].prompt_marks[0].occurrence;
invalidMarkerCases[2].prompt_marks = [{type: 'underline', text: 'time and'}, {type: 'underline', text: 'and time'}];
for (const q of invalidMarkerCases) {
  markerFixture([q]); boot(); await settlePresentation();
  assert.equal(underlines().length, 0);
  assert.ok(choiceNodes().every(button => button.disabled));
  assert.equal(JSON.parse(storage[markerStorageKey]).runs[0].answers.length, 0);
}
markerFixture([legacyMarkedQuestion]);
const staleMetadata = structuredClone(markerMetadata);
staleMetadata.questions[legacyMarkedQuestion.id].prompt += ' A changed prompt.';
mockPayloads.set('./data/question-presentations.json', staleMetadata); boot(); await settlePresentation();
assert.equal(underlines().length, 0);
assert.ok(choiceNodes().every(button => button.disabled));

// A delayed correction paints only the current prompt; it cannot navigate out
// of history/settings, reset timing, or re-permute an already saved question.
markerFixture([legacyMarkedQuestion]);
let releasePresentation;
presentationFetchOverride = () => new Promise(resolve => { releasePresentation = resolve; });
boot();
assert.ok(choiceNodes().every(button => button.disabled));
const beforeCorrection = storage[markerStorageKey];
nodes.historyBtn.onclick();
releasePresentation({ok: true, json: async () => structuredClone(markerMetadata)});
await settlePresentation();
assert.ok(nodes.body.textContent.includes('本地历史'));
assert.deepEqual(JSON.parse(storage[markerStorageKey]).runs[0].queue, JSON.parse(beforeCorrection).runs[0].queue);

markerFixture([legacyMarkedQuestion]);
const markerDeadlines = [];
apiTimers = {set(callback) { markerDeadlines.push(callback); return markerDeadlines.length; }, clear() {}};
presentationFetchOverride = () => new Promise(() => {});
boot(); markerDeadlines[0](); await settlePresentation();
assert.equal(underlines().length, 0);
assert.ok(choiceNodes().every(button => button.disabled));
assert.ok(nodes.body.textContent.includes('暂不可作答'));
apiTimers = null; presentationFetchOverride = null;

// Reading is presented before the question. The mechanism belongs only in the
// post-answer explanation, and refresh keeps the actual material and first pick.
const readingQuestion = question('reading-style-visible', 'reading-style');
Object.assign(readingQuestion, {format: 'english1_reading', target: 'hidden diagnostic mechanism',
  passage: 'A complete paragraph comes first. <em>This remains literal text.</em>\n\nA second paragraph develops its argument.',
  q: 'The author suggests that'});
markerFixture([readingQuestion, ...dailyQuestionsForAuto.slice(1)]); boot();
await settlePresentation();
let readingBody = nodes.body.textContent;
assert.ok(readingBody.indexOf(readingQuestion.passage) < readingBody.indexOf(readingQuestion.q));
assert.ok(readingBody.includes('<em>This remains literal text.</em>'));
assert.equal(descendants(nodes.body).filter(n => n.tag === 'em').length, 0);
assert.ok(!readingBody.includes(readingQuestion.target));
const readingState = JSON.parse(storage[markerStorageKey]);
choiceNodes()[0].click();
assert.ok(nodes.body.textContent.includes(readingQuestion.target));
assert.ok(nodes.body.textContent.includes('短文大意') && nodes.body.textContent.includes('答案依据'));
const firstReadingResult = JSON.parse(storage[markerStorageKey]);
boot(); await settlePresentation();
const refreshedReading = JSON.parse(storage[markerStorageKey]);
assert.deepEqual(refreshedReading.runs[0].queue, readingState.runs[0].queue);
assert.deepEqual(refreshedReading.runs[0].answers, firstReadingResult.runs[0].answers);

// A vocabulary or reference question can mark its wording in a locked passage,
// including when an existing answer and its shuffled choices are restored.
const november25 = JSON.parse(fs.readFileSync('data/days/2026-11-25.json', 'utf8'));
const referenceQuestion = november25.questions.find(q => q.id === 'pb19-orchard-reference');
markerFixture([referenceQuestion]);
data.date = november25.date; simulatedDay = data.date;
const referenceKey = 'kaoyan.daily.v3.' + data.date;
boot();
const referenceMark = underlines()[0];
const markedPassage = () => descendants(nodes.body).find(node => node.className === 'sentence reading-passage');
assert.deepEqual(underlines().map(node => node.textContent), ['their']);
assert.equal(referenceMark.style.textDecorationLine, 'underline');
assert.equal(markedPassage().children.map(node => node.textContent).join(''), referenceQuestion.passage);
assert.ok(!nodes.body.textContent.includes(referenceQuestion.target));
choiceNodes()[0].click();
const referenceResult = storage[referenceKey];
const referenceChoices = choiceNodes().map(node => node.textContent);
boot(); await settlePresentation();
assert.deepEqual(underlines().map(node => node.textContent), ['their']);
assert.equal(storage[referenceKey], referenceResult);
assert.deepEqual(choiceNodes().map(node => node.textContent), referenceChoices);

const scopedWord = question('passage-word-scope', 'word-scope');
scopedWord.passage = 'The seal was intact. A clerk noted it on the envelope.\n\nTo seal the gap, the carpenter used resin. She later resealed the door.';
for (const [stem, prefix] of [
  ['The word “seal” in Paragraph 2 most nearly means', 'To '],
  ['What does "seal" mean in the opening sentence?', 'The '],
  ['What does "seal" mean?', null],
  ['Why does the author mention the "seal"?', null],
]) {
  scopedWord.q = stem;
  markerFixture([scopedWord]); boot(); await settlePresentation();
  assert.deepEqual(underlines().map(node => node.textContent), prefix ? ['seal'] : []);
  if (prefix) assert.ok(markedPassage().children[0].textContent.endsWith(prefix));
  assert.ok(choiceNodes().every(node => !node.disabled), 'optional passage marking must not block answering');
}
const markedPhrase = question('passage-phrase', 'phrase');
markedPhrase.q = 'In this passage, "crew\'s fund" is closest in meaning to';
markedPhrase.passage = 'The crew’s fund paid for the repairs. A sign read <em>repairs first</em>.';
markerFixture([markedPhrase]); boot(); await settlePresentation();
assert.deepEqual(underlines().map(node => node.textContent), ['crew’s fund']);
assert.equal(markedPassage().children.map(node => node.textContent).join(''), markedPhrase.passage);
assert.ok(!descendants(markedPassage()).some(node => node.tag === 'em'));

// Every reviewed range must render exactly once and only in the original text.
const december1 = JSON.parse(fs.readFileSync('data/days/2026-12-01.json', 'utf8'));
const bankPassages = fs.readdirSync('data/questions').filter(name => name.endsWith('.json'))
  .flatMap(name => JSON.parse(fs.readFileSync('data/questions/' + name, 'utf8')));
for (const [id, entry] of Object.entries(markerMetadata.passage_questions)) {
  const q = december1.questions.find(item => item.id === id) || bankPassages.find(item => item.id === id);
  assert.ok(q, id);
  markerFixture([q]); mockPayloads.set('./data/question-presentations.json', markerMetadata);
  boot(); await settlePresentation();
  assert.deepEqual(underlines().map(node => node.textContent), [entry.text], id);
  assert.ok(descendants(markedPassage()).includes(underlines()[0]), id);
  assert.equal(markedPassage().children.map(node => node.textContent).join(''), q.passage, id);
  assert.ok(choiceNodes().every(node => !node.disabled), id);
}
const stalePassage = structuredClone(december1.questions.find(q => q.id === 'refresh-costs-port-rates'));
stalePassage.passage += ' This revision does not match the reviewed source.';
markerFixture([stalePassage]); mockPayloads.set('./data/question-presentations.json', markerMetadata);
boot(); await settlePresentation();
assert.equal(underlines().length, 0, 'never reuse a reviewed range on a changed passage');

// A design issue must not acquire a fabricated missing-underline explanation.
const affectedSource = JSON.parse(fs.readFileSync('data/days/2026-11-17.json', 'utf8'));
const affectedQuestion = affectedSource.questions.find(q => q.id === 'r18t2-role-route-evidence');
markerFixture([affectedQuestion]);
data.date = '2026-11-17'; simulatedDay = data.date;
presentationFetchOverride = async () => ({ok: true, json: async () => structuredClone(markerMetadata)});
boot(); await settlePresentation();
assert.ok(nodes.qualityNotice.textContent.includes('题目质量影响'));
assert.ok(nodes.body.textContent.includes('原版把假想读者'));
assert.ok(!nodes.body.textContent.includes('此划线是维护时补充'));
assert.equal(underlines().length, 0);

// A fixed per-sheet answer quota reveals the last key after seven explanations.
// Force the same independent permutation for each item: it must be permitted
// to put every key in the same slot, while all option/key mappings remain valid.
const realRandom = Math.random;
try {
  Math.random = () => 0;
  const independentQuestions = Array.from({length:8}, (_,i) => question('independent-' + i, 'independent-' + i));
  markerFixture(independentQuestions); boot(); await settlePresentation();
  const independentRun = JSON.parse(storage[markerStorageKey]).runs[0];
  assert.equal(new Set(independentRun.queue.map(q=>q.a)).size, 1);
  independentRun.queue.forEach((q,i)=>assert.equal(q.o[q.a],independentQuestions[i].o[independentQuestions[i].a]));
} finally {
  Math.random = realRandom;
}

console.log('UI tests passed: submission, storage, timing, prompt underlines, scoped passage marks, literal reading text and quality notices.');
