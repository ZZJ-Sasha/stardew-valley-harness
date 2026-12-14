"use strict";

const $ = selector => document.querySelector(selector);
const view = $("#view");
const escapeHTML = value => String(value ?? "").replace(/[&<>"']/g, c =>
  ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
function replaceIfChanged(selector, content) {
  const node = $(selector);
  if (node.dataset.content !== content) {
    node.innerHTML = content;
    node.dataset.content = content;
  }
}

const places = {Farm: "农场", BusStop: "公交站", Town: "鹈鹕镇", SeedShop: "皮埃尔杂货店"};
const crops = {"472": "防风草", "477": "羽衣甘蓝"};
const titles = {care: "打理农场", water: "浇水", harvest: "收获", grow: "种植", buy: "买种子",
  clear: "清理杂物", till: "锄地", plant: "只播种", outbound: "去杂货店", returning: "回农场",
  survey: "检查农场", resume: "继续上次任务", repeat: "复查上次任务"};
const examples = {care: "成熟的收获，缺水的浇水", clear: "只清理杂物", till: "把已经清理好的土地锄好",
  outbound: "去皮埃尔杂货店", returning: "回农场", resume: "继续"};
const line = (path) => `<svg class="line" aria-hidden="true" viewBox="0 0 24 24"><path d="${path}"/></svg>`;
const right = line("m9 6 6 6-6 6");
const pixel = id => `<svg class="pixel" aria-hidden="true"><use href="/static/icons.svg#${id}"/></svg>`;
const row = (label, value, cls="") =>
  `<div class="row"><span>${label}</span><b class="${cls}">${escapeHTML(value)}</b></div>`;
const button = (label, act, cls="secondary", disabled=false) =>
  `<button class="${cls}" data-do="${act}" ${disabled ? "disabled" : ""}>${label}</button>`;
const back = () => button("返回首页", "home", "plain");
const title = text => `<div class="stack-title">${button(line("m15 6-6 6 6 6")+"返回", "home", "plain")}<h2>${text}</h2></div>`;
const time = clock => [Math.floor(clock/100), clock%100].map(v => String(v).padStart(2,"0")).join(":");
const active = t => t && ["running","stopping"].includes(t.status);
let scene = {}, task = null, page = "loading", form, draft, lastSeen = "", inputText = "";
let busy = false, checking = null, timer, revision = 0, stateAt = 0;
const can = kind => scene.actions?.includes(kind);

async function api(path, body) {
  let response;
  try {
    response = await fetch("/api/" + path, body === undefined ? {} :
        {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
  } catch {
    throw new Error("面板连接中断。请检查面板启动窗口，恢复后会重新读取任务。");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "无法核实当前状态，请重新检查游戏。");
  return data;
}

function notice(text="") {
  $("#notice").textContent = text;
  $("#notice").hidden = !text;
}

function show(html, name) {
  clearTimeout(timer);
  revision++;
  const focus = document.activeElement?.dataset.focus;
  view.innerHTML = html;
  if (page === name && focus) view.querySelector(`[data-focus="${focus}"]`)?.focus({preventScroll:true});
  if (page !== name) window.scrollTo(0,0);
  page = name;
  view.dataset.page = name;
}

function header() {
  const s = active(task) ? task : scene;
  const ready = active(task) || s.ready;
  $("#link").className = ready ? "online" : "";
  $("#link").textContent = ready ? "已连接" : "待连接";
  $("#date").textContent = ready ? "春季 2 日  ·  " + time(s.clock) : "等待进入农场";
  replaceIfChanged("#where", ready ? `${pixel("sun")}晴天 · ${places[s.location] || "行程中"}` : "先在游戏里选择存档");
  const metric = (icon,label,value) =>
    `<div class="metric">${pixel(icon)}${label}<b>${escapeHTML(value)}</b></div>`;
  replaceIfChanged("#resources", ready ? ((s.money == null ? "" : metric("coin","金币",s.money))
      + metric("energy","体力",Math.floor(s.stamina)) + metric("drop","水量",s.water >= 0 && s.water != null ? s.water : "—")) : "");
}

function command() {
  const example = can("grow") ? "帮我种五格防风草" : can("harvest") ? "只收获上排的防风草" :
    scene.location === "Farm" ? "浇上排最右边的三株" : can("buy") ? "买两颗防风草种子" : "回农场";
  return `<div class="commands"><form class="entry" id="command">
      <input type="text" id="text" aria-label="中文任务" maxlength="200" required autocomplete="off"
        value="${escapeHTML(inputText)}" placeholder="想让我帮你做什么？">
      <button type="submit" id="send" aria-label="发送任务">${line("M20 4 3 11l7 3 3 7 7-17Zm-10 10 6-6")}</button>
    </form><button class="plain example" data-do="example">试试<span>${example}</span></button></div>`;
}

function home() {
  draft = null;
  const s = scene, r = s.resume;
  header();
  if (!s.ready) {
    show(`<div class="stack center"><h2>连接你的农场</h2><p>${escapeHTML(s.message)}</p>
          ${button("重新检查", "refresh", "primary")}</div>`, "home");
    return;
  }
  if (r) {
    const left = r.purchase - r.bought;
    show(`<section class="stack"><h2>上次任务还没有完成</h2><p>${escapeHTML(r.text)}</p>
      <div class="summary">${r.purchase ? row("已经购买",r.bought+" / "+r.purchase+" 颗")
        +row("已花费", r.spent+" 金")+row("还需购买",left+" 颗") : ""}
      ${r.expected ? row("已完成",r.resolved+" / "+r.expected+" 格") : ""}
      ${row("当前位置", places[s.location])}</div>
      ${button("继续完成任务","resume","primary")}
      ${can("returning") ? button("结束采购并回农场","abandon") : can("grow") ? "" : button("结束这次安排","abandon")}
      ${can("grow") ? button("另行安排","fresh") : ""}</section>`, "home");
    return;
  }
  if (s.location !== "Farm") {
    show(`<section class="stack"><h2>你在${places[s.location]}</h2>
      <div class="summary">${Object.entries(crops).map(([id,name]) => row(name+"种子",s.seeds[id]+" 颗")).join("")}</div>
      ${button("回农场","returning","primary")}
      ${["buy","outbound"].filter(can).map(k => button(titles[k],k)).join("")}
      <p>回到农场后，可以接着种植和打理作物。</p></section>${command()}`, "home");
    return;
  }
  const figure = (count,unit,label) => `<div class="figure"><div><b>${count}</b>${unit}</div>${label}</div>`;
  const nothing = !s.harvest && !s.thirsty;
  const action = key => button(pixel(key)+titles[key]+right, key, "action");
  const extra = ["clear","till","plant","outbound"].filter(can);
  const banner = task?.status === "success" && task.kind === "care" && nothing && s.available > 0;
  show(`<section><div class="bar"><h2>今天的农场</h2></div>
    <div class="totals">${can("harvest") ? figure(s.harvest,"株","可以收获") : ""}
      ${figure(s.thirsty,"株","需要浇水")}${can("grow") ? figure(s.available,"格","可以种植") : ""}</div>
    ${banner ? `<div class="banner">农场已经打理好了，还有空地可以种植。${button("去种植","grow")}</div>`
      : button(pixel("spark")+`<span>${nothing ? "今天已经打理好了" : can("care") ? "帮我打理农场" : "帮我浇水"}
        ${!nothing && can("care") ? "<small>自动收获 · 自动浇水</small>" : ""}</span>`+pixel("spark"),
        can("care") ? "care":"waterAll","primary care",nothing)}
    </section>
    <section><div class="bar"><h3>单独安排</h3>${extra.length ? '<button data-do="more" class="plain" aria-expanded="false" aria-controls="more">更多操作'+right+'</button>' : ""}</div>
    <div class="actions">${["water","harvest","grow","buy"].filter(can).map(action).join("")}</div>
    <div class="actions more" id="more" hidden>${extra.map(k=>button(titles[k]+right,k,"action")).join("")}</div></section>
    ${command()}`, "home");
}

function chips(key,label,values) {
  return `<fieldset><legend>${label}</legend><div class="chips">${Object.entries(values).map(([id,name]) =>
    `<button data-key="${key}" data-value="${id}" data-focus="${key}${id}" aria-pressed="${form[key] === id}">${name}</button>`).join("")}</div></fieldset>`;
}

function editor() {
  const {kind,qty,scope,extra} = form;
  const growing = ["grow","plant"].includes(kind);
  const max = kind === "buy" ? 99 : kind === "water" ? Math.max(1,scene.dry ?? 16) : scope === "上排" ? 9 : scope === "下排" ? 7 : 16;
  form.qty = Math.min(max,qty);
  const unit = kind === "buy" ? "颗" : kind === "water" ? "株" : "格";
  const count = kind === "grow" || kind === "buy" || (kind === "water" && scope === "数量");
  const ranges = kind === "water" ? {"":"缺水幼苗","上排":"上排幼苗","下排":"下排幼苗","数量":"按数量"}
    : {"":growing ? "自动选地" : "全部", "上排":"上排", "下排":"下排"};
  draft = null;
  show(`<section class="stack">${title((extra ? "再" : "")+titles[kind])}
    ${kind === "water" ? "" : chips("seed", kind === "buy" ? "购买哪种种子？" : "作物品种",
      kind === "harvest" ? {all:"全部品种",...crops} : crops)}
    ${kind === "buy" ? "" : chips("scope",growing ? "种植位置" : "操作范围",ranges)}
    ${count ? `<div><div class="label">${kind === "buy" ? "新增购买数量" : titles[kind]+"数量"}</div>
      <div class="counter"><button data-do="minus" data-focus="minus" aria-label="减少数量" ${form.qty<=1?"disabled":""}>−</button>
      <output class="counter-value">${form.qty} ${unit}</output>
      <button data-do="plus" data-focus="plus" aria-label="增加数量" ${form.qty>=max?"disabled":""}>＋</button></div></div>` : ""}
    ${kind === "water" && count ? "<p>按土壤干湿选择作物，可能包含已成熟的作物。</p>":""}
    ${kind === "plant" ? "<p>只在已锄好的地上播种，不补买种子，也不浇水。</p>" : ""}
    <div id="quote" class="stack" aria-live="polite">正在核对农场…</div></section>`, "edit");
  const rev = revision;
  timer = setTimeout(async () => {
    try {
      const proposal = await api("tasks/prepare",{text:formText(),version:scene.version});
      if (revision !== rev) return;
      draft = proposal;
      $("#quote").innerHTML = quote(proposal);
    } catch (e) {
      if (revision === rev) $("#quote").innerHTML = `<p>${escapeHTML(e.message)}</p>${back()}`;
    }
  },180);
}

function formText() {
  const {kind,qty,scope,extra,seed} = form;
  const crop = crops[seed];
  if (kind === "grow") return (scope ? "在"+scope : "") + (extra ? "再" : "") + "种"+qty+"格"+crop;
  if (kind === "plant") return "只"+(scope ? "在"+scope : "")+"播种"+crop;
  if (kind === "buy") return (extra ? "再" : "")+"买"+qty+"颗"+crop+"种子";
  if (kind === "harvest") return "收获"+scope+"成熟的"+(crop || "作物");
  return scope === "数量" ? "浇"+qty+"株作物" : "只浇"+scope+"缺水幼苗";
}

function quote(q) {
  const {kind,seed,expected,feasible,purchase,price,stock,stockFeasible,money} = q;
  const total = price * purchase;
  const grow = kind === "grow", buy = kind === "buy";
  const unit = buy ? "颗" : ["water","harvest","care"].includes(kind) ? "株" : "格";
  const repeated = kind === "repeat";
  let lines = "";
  if (seed && (grow || buy || kind === "plant" || purchase)) lines += row(crops[seed]+"种子 · 已有",stock+" 颗");
  if (purchase) {
    lines += row(grow && stockFeasible != null ? "还需补买" : "本次购买",purchase+" 颗 × "+price+" 金");
    lines += row("预计花费",total+" 金","cost") + row("购买后余额",(money-total)+" 金");
  }
  if (expected && !repeated && (!buy || feasible < expected) && kind !== "resume")
    lines += row("本次可完成", feasible+" / "+expected+" "+unit,feasible === expected ? "good":"cost");
  const impossible = !feasible && (grow || buy || ["harvest","clear","till","plant"].includes(kind)
      || (kind === "water" && expected > 0));
  const empty = kind === "harvest" ? "这里没有成熟的目标作物。" : kind === "water" ?
    "水量或体力不足，暂时无法浇水。" : "目前没有可操作的目标。";
  let label = kind === "resume" ? "继续完成" : buy ? "购买 "+purchase+" 颗种子" :
    grow ? (purchase ? "补买并种植 " : "开始种植 ")+feasible+" 格" : repeated ? "核对上次结果" : "开始"+titles[kind];
  if (purchase) label += " · "+total+" 金";
  return `${lines ? '<div class="summary">'+lines+"</div>" : ""}
    ${purchase ? "<p>"+(scene.location === "SeedShop" ? "将按柜台报价逐颗买入。" :
      "需要去皮埃尔杂货店。"+(scene.clock<900?"提前到达会等到 09:00 开门。":""))+"</p>" : ""}
    ${q.reason ? "<p>"+escapeHTML(q.reason)+"</p>" : ""}
    ${impossible && !q.reason ? "<p>"+empty+"</p>" : ""}
    ${repeated ? "<p>这一批已经结束。复查不会再次购买或种植。</p>":""}
    ${impossible ? "" : button(label,purchase?"purchase":"execute","primary")}
    ${stockFeasible ? button("只用已有种子，种 "+stockFeasible+" 格","stock") : ""}
    ${repeated && ["grow","buy"].includes(form?.kind) && page === "edit" ? button(form.kind==="grow"?"再种一批":"再买一批","extra"):""}
    ${button("取消","home","plain")}`;
}

function counts(t) {
  const repeated = t.kind === "repeat";
  if (repeated) return "";
  let html = t.harvested ? row("已收获",t.harvested+" 株") : "";
  if (t.watered) html += row("已浇水",t.watered+" 株");
  if (t.purchase) html += row("已购买"+(crops[t.seed]||"")+"种子",t.bought+" / "+t.purchase+" 颗")
    +row("实际花费", t.spent+" 金", "cost");
  if (t.expected && ["grow","clear","till","plant","resume"].includes(t.kind) && (t.kind !== "resume" || t.isProduction))
    html += row("已完成"+(t.kind === "grow" || t.kind === "resume" ? crops[t.seed]||"" : ""),t.resolved+" / "+t.expected+" 格","good");
  if (t.money != null && t.purchase) html += row("剩余金币",t.money+" 金");
  return html ? '<div class="summary">'+html+'</div>' : "";
}

function running() {
  header();
  const t = task, stop = t.status === "stopping";
  const seq = ["planning", ...t.steps];
  if (t.phase === "waiting" && !seq.includes("waiting")) {
    const arrived = seq.indexOf("outbound");
    if (arrived > 0) seq[arrived] = "town";
    seq.splice(Math.max(1,arrived+1), 0, "waiting");
  }
  if (["grow","plant","water","care","harvest","clear","till"].includes(t.kind) || t.isProduction) seq.push("production");
  if (!seq.includes(t.phase) && t.phase !== "done") seq.splice(1,0,t.phase);
  const index = t.phase === "done" ? seq.length : seq.indexOf(t.phase);
  const labels = {town:"抵达鹈鹕镇",planning: "核对资源，安排任务",outbound:"前往杂货店",waiting:"等待 09:00 开门",
    shopping:"购买 "+t.purchase+" 颗种子", returning:"返回农场",production: t.kind === "grow" ? "种植并浇水" : titles[t.kind]};
  const noun = t.kind === "grow" ? "种植 "+t.expected+" 格"+crops[t.seed] : titles[t.kind];
  const elapsed = Math.floor(t.elapsed/60)+" 分 "+t.elapsed%60+" 秒";
  const percent = t.expected && (t.kind !== "buy") && t.phase === "production" ?
    `<progress max="${t.expected}" value="${t.resolved}" aria-label="已完成任务"></progress>` : "";
  const html = `<section class="stack">
    <h2>${stop ? "正在停止…" : noun}</h2>
    <p class="status" role="status">${stop ? "正在核实最后一个动作，请稍候。" : escapeHTML(t.action)+"…"}</p>
    ${t.purchase ? row("预计花费", t.purchase*t.price+" 金") : ""}
    <ol class="timeline">${seq.map((key,i) =>
      `<li class="${i<index?"done":i===index?"now":""}">${labels[key]}</li>`).join("")}</ol>
    ${counts(t)}${percent}${row("已用时间",elapsed)}
    <p>请在游戏窗口观看，执行期间不要操作角色。</p>
    ${button(stop?"正在停止…":"停止任务","stop","secondary stop",stop)}
  </section>`;
  const focused = document.activeElement?.dataset.do === "stop";
  show(html,"running");
  if (focused) view.querySelector(".stop").focus({preventScroll:true});
}

function result() {
  const t = task;
  const heading = {success:({repeat:"已复查上次任务",resume:"上次任务已完成",outbound:"已到达杂货店",
      returning:"已回到农场",buy:"种子已买好",care:"打理完成"})[t.kind] || titles[t.kind]+"完成",
    stopped:"任务已停止", partial:"部分完成", choice:t.choices.length ? "下一步怎么做？" : "没有剩余待办"}[t.status];
  const good = t.status === "success";
  let message = t.reason;
  if (good && t.kind === "grow") message = "新种下的作物都已经浇好水了。";
  if (good && t.kind === "care" && !scene.harvest && !scene.thirsty && scene.available) message = "农场已经打理好了，还有空地可以种植。";
  if (t.status === "choice") message = t.choices.length ? "选一个范围继续，或返回首页。" : "这批农活已经处理好了。";
  if (good && t.kind === "repeat") message = "这一批已核对，没有重复操作。";
  if (good && t.kind === "buy" && t.location === "SeedShop") message = "种子已放进背包，角色还在杂货店。";
  let next = "";
  if (scene.resume) next = button("查看剩余任务","home","primary");
  else if (t.choices.length) next = t.choices.map((label,i) =>
    button(escapeHTML(label.replace(/（[AB]\d+.*?）/g,"")),"choice:"+i)).join("");
  else if (can("returning")) next = button("回农场","returning","primary");
  else if (can("grow") && scene.available && (t.kind === "grow" || (good && ["care","harvest"].includes(t.kind))))
    next = t.kind === "grow" ? button("再种一些","moreGrow","primary") : button("去种植","grow","primary");
  if (can("buy") && t.kind === "buy" && good) next += button("再买一些","moreBuy");
  if (t.kind === "survey" && good) {
    const farm = scene.location === "Farm" ? row("成熟作物",scene.harvest+" 株")
      +row("缺水幼苗",scene.thirsty+" 株")+(can("grow") ? row("可用土地",scene.available+" 格") : "") : "";
    const seeds = (can("grow") || scene.money != null) ? Object.entries(crops)
      .map(([id,name])=>row(name+"种子",scene.seeds[id]+" 颗")).join("") : "";
    next = '<div class="summary">'+farm+seeds+'</div>'+next;
  }
  show(`<section class="stack"><div class="stack-title">${pixel(good?"spark":"leaf")}<h2>${heading}</h2></div>
    ${counts(t)}<p>${escapeHTML(message)}</p>${next}${back()}</section>`,"result");
}

async function inspectTask(text) {
  const q = await api("tasks/prepare",{text, version:scene.version});
  if (q.purchase || (q.reason && q.feasible < q.expected) || (!q.feasible && ["buy","grow"].includes(q.kind))) {
    draft = q;
    show(`<section class="stack">${title("确认这次安排")}<p>${escapeHTML(text)}</p>${quote(q)}</section>`,"confirm");
    return;
  }
  await submit(q,"execute");
}

async function submit(q,decision,choice=null) {
  const endpoint = q.kind === "resume" ? "tasks/resume" : "tasks";
  task = await api(endpoint,{token:q.token, decision, choice});
  inputText = "";
  draft = null;
  lastSeen = "";
  running();
}

async function sync(force=false) {
  if (!force && (checking || busy)) return;
  // 自动轮询可以跳过一轮，手动刷新和切回前台必须等上一轮结束再读。
  while (checking) await checking;
  checking = readPanel(force);
  try {
    await checking;
  } finally {
    checking = null;
  }
}

async function readPanel(force) {
  const start = revision;
  try {
    let current = (await api("tasks/current")).task;
    if (revision !== start || (busy && !force)) return;
    if (active(current)) {
      task = current;
      notice();
      running();
      return;
    }
    const reconnecting = page === "offline";
    const finished = current && current.id !== lastSeen;
    if (!finished && !force && !reconnecting && (page !== "home" || Date.now()-stateAt < (scene.ready ? 15000 : 3500))) return;
    const next = await api("state");
    if (revision !== start || (busy && !force)) return;
    // 读档变化会清空服务端的历史结果。
    if (finished) current = (await api("tasks/current")).task;
    if (revision !== start || (busy && !force)) return;
    const changed = JSON.stringify(scene) !== JSON.stringify(next);
    scene = next;
    stateAt = Date.now();
    task = current;
    if (reconnecting) notice();
    header();
    if (active(current)) return running();
    if (finished && current && scene.ready) {
      lastSeen = current.id;
      result();
    } else if (force || reconnecting || page === "running" || (changed && page === "home" &&
              !$("#command")?.contains(document.activeElement) && !$("#more:not([hidden])"))) {
      home();
    }
  } catch (e) {
    if (revision !== start || (busy && !force)) return;
    notice(e.message);
    $("#link").className = "";
    $("#link").textContent = "连接中断";
    if (page !== "offline") {
      // 不再显示失联前的报价。恢复时只读回任务和现场，不重发操作。
      draft = null;
      show('<div class="stack center"><h2>正在重新连接</h2><p>已开始的任务可能仍在执行。</p></div>', "offline");
    }
  }
}

async function act(action, target) {
  if (busy || !action) return;
  notice();
  busy = true;
  target.disabled = true;
  const original = target.textContent;
  try {
    if (action === "home") {home(); return;}
    if (action === "fresh") {scene.resume = null; home(); return;}
    if (action === "refresh") {await sync(true); return;}
    if (action === "more") {
      const more = $("#more");
      more.hidden = !more.hidden;
      target.setAttribute("aria-expanded",String(!more.hidden));
      return;
    }
    if (action === "example") {
      inputText = target.querySelector("span").textContent;
      $("#text").value = inputText;
      $("#text").focus();
      return;
    }
    if (["water","harvest","buy","grow","plant","moreGrow","moreBuy"].includes(action)) {
      const kind = {moreGrow:"grow",moreBuy:"buy"}[action] || action;
      const extra = action.startsWith("more");
      form = {kind,extra,qty:extra?2:kind==="grow"?5:3,scope:"",
        seed:kind === "harvest" ? "all" : extra && task?.seed ? task.seed : "472"};
      editor(); return;
    }
    if (action === "option") {
      form[target.dataset.key] = target.dataset.value;
      editor(); return;
    }
    if (action === "extra") {form.extra=true; editor(); return;}
    if (action === "plus" || action === "minus") {form.qty += action === "plus"?1:-1; editor(); return;}
    if (action === "abandon") {
      const away = scene.location !== "Farm";
      show(`<section class="stack"><h2>结束这次安排？</h2>
        <p>保留已经完成的工作，取消剩余任务。${away ? "角色会直接回农场，买到的种子仍在背包里。" : ""}</p>
        ${button(away ? "结束并回农场" : "确认结束","returning","primary")}${back()}</section>`,"abandon");return;
    }
    if (action === "stop") {
      task = await api("tasks/"+task.id+"/stop",{});
      if (active(task)) running();
      return;
    }
    target.setAttribute("aria-busy","true");
    if (["execute","purchase","stock"].includes(action)) await submit(draft,action);
    else if (action.startsWith("choice:")) await submit(task,"execute",Number(action.split(":")[1]));
    else await inspectTask(action === "send" ? inputText.trim() : action === "waterAll" ? "只浇缺水幼苗" : examples[action]);
  } catch (e) {
    if (["execute","purchase","stock"].includes(action) || action.startsWith("choice:")) home();
    notice(e.message);
  } finally {
    target.removeAttribute("aria-busy");
    if (target.isConnected && target.textContent === original) target.disabled = false;
    busy = false;
  }
}

view.addEventListener("click",event=>{
  const b = event.target.closest("button");
  if (b && b.id !== "send") act(b.dataset.key ? "option":b.dataset.do,b);
});
view.addEventListener("submit",event=>{
  event.preventDefault();
  act("send",$("#send"));
});
view.addEventListener("input",event=>{inputText=event.target.value;});
$("#refresh").addEventListener("click",event=>act("refresh",event.currentTarget));
document.addEventListener("visibilitychange",()=>{if (!document.hidden) sync(page === "home");});
setInterval(()=>{if (!document.hidden) sync();},1000);
sync(true);
