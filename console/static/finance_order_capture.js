// Calendar-day pulls are resumable. Only source identifiers and progress stay in this tab.
(() => {
  "use strict";
  const main=document.querySelector(".main-content:not([hidden])")||document;
  const root=main.querySelector("[data-finance-ledger]");
  const api=root?.financeApi;
  if (!api || api.installOrderCapture) return;
  api.installOrderCapture=({el,bar,note,action,control,check,table,modal,channels,allocating,state,month,
    useBusinessMonth,refresh,disclosure})=>{
    const {send,today}=api;
    const base="/finance/business/";
    const date=(label,value)=>control(label,null,value,"date");
    function setView(start,end) {
      state.page=1;state.search=state.channel="";state.filter="all";
      state.day=start===end?start:"";useBusinessMonth(start.slice(0,7));
      return refresh();
    }
    function chooseSources(opener) {
      const book=root.dataset.bookId;
      const cacheKey="finance:shipping:"+root.dataset.userId+":"+book;
      const start=date("开单起日",state.day||month.value+"-01"),end=date("开单止日",state.day||api.periodDate());
      const sources=el("div",null,"fo-sources");
      const batches=el("div",null,"finance-stack fo-results fo-shipping-results");
      const flags=[];
      const lines=new Map();
      const info=note("选择平台后，勾选已授权的寄件账号。每个账号逐日查询，只在清单完整时导入。");
      const status=note("");
      status.setAttribute("role","status");
      const labelOf=(source,account)=>{
        const platform=source==="local"?"博益电子单和专线单":channels[source];
        if (!account) return platform;
        const pick=flags.find(f=>f.source===source)?.picks.find(p=>p.account===account);
        return platform+" · "+(pick?.text||account);
      };
      let jobs=[], busy=false, pause=false, changed=false;
      const caption=note("");
      const checkbox=(text,box)=>{
        const label=el("label",text,"finance-check");
        label.prepend(box);return label;
      };
      for (const source of ["yunda","ronghui","best",...(allocating()?["local"]:[])]) {
        const label=labelOf(source);
        const enabled=check(label);
        const accounts=el("div",null,"fo-accounts");
        const entry={source,enabled,picks:[],loaded:source==="local"};
        flags.push(entry);
        const update=async()=>{
          if (entry.loaded || enabled.disabled) return;
          enabled.disabled=true;accounts.hidden=false;
          accounts.replaceChildren(note("正在核对可用账号…"));
          try {
            const result=await send(base+"pull",{source});
            if (!dialog.open || book!==root.dataset.bookId) return;
            if (!result.accounts?.length) throw new Error("没有可供拉取的账号。");
            accounts.replaceChildren();entry.picks=[];
            for (const account of result.accounts) {
              const text=account.label===account.id?account.id:account.label+" · "+account.id;
              const box=check(label+" "+text);
              entry.picks.push({account:account.id,text,box});
              accounts.append(checkbox(text,box));
            }
            entry.loaded=true;accounts.hidden=!enabled.checked;
            if (jobs.length && !busy) draw();
          } catch(err) {
            if (!dialog.open || book!==root.dataset.bookId) return;
            accounts.replaceChildren(note(err.message),action("重试读取",update));
          } finally {enabled.disabled=false;}
        };
        entry.load=update;
        enabled.onchange=()=>{
          accounts.hidden=!enabled.checked;
          if (enabled.checked) update();
        };
        sources.append(bar(checkbox(label,enabled),accounts));
      }
      function persist() {
        try {
          sessionStorage.setItem(cacheKey,JSON.stringify(jobs.map(({source,account,day,request,done,counts})=>
            ({source,account,day,request,done,counts}))));
        } catch {status.textContent="此浏览器未允许保存进度，请保留窗口至查询结束。";}
      }
      const countText=(c,source)=>c.total===0 && !c.alerts?"无数据":
        "读取 "+c.total+" · 新增 "+c.created+" · 重复 "+c.duplicates+" · 变更 "+c.changed+
        (source==="yunda"?" · 新湘剔除 "+(c.xinxiang||0)+" · 归属待核实 "+(c.pending||0):"")+
        " · 作废 "+c.cancelled+" · 异常 "+c.conflicts+(c.alerts>c.changed?" · 原站缺少 "+(c.alerts-c.changed):"");
      function draw() {
        const left=jobs.filter(j=>!j.done);
        retry.hidden=!left.length || busy;
        retry.textContent="续查未完成的 "+left.length+" 项";
        stop.hidden=!busy;startBtn.disabled=busy;sources.inert=busy;
        start.disabled=end.disabled=busy;
        const completed=jobs.filter(j=>j.done && j.counts);
        const total=key=>completed.reduce((n,j)=>n+(j.counts[key]||0),0);
        caption.textContent=jobs.length?"已读回 "+completed.length+" / "+jobs.length+" 个账号日 · "+
          "新增待核对 "+total("created")+" 票 · 重复 "+total("duplicates")+" 票 · "+
          (jobs.some(j=>j.source==="yunda")?"新湘剔除 "+total("xinxiang")+" 票 · 归属待核实 "+total("pending")+" 票 · ":"")+
          "其他待处理 "+
          (total("conflicts")+total("alerts"))+" 票 · 未完成 "+left.length+" 项":"";
        batches.replaceChildren();lines.clear();
        if (jobs.length) {
          const line=table(batches,["平台与账号","开单日","读取结果"]);
          for (const job of jobs) {
            const result=el("span",job.message||(job.done?countText(job.counts,job.source):"待查询"));
            if (job.failed) result.classList.add("finance-problem");
            line(labelOf(job.source,job.account),job.day,result);
            lines.set(job,result);
          }
        }
      }
      function buildJobs() {
        if (!start.value || !end.value || start.value>end.value || end.value>today())
          throw new Error("请选择有效的起止日，止日不能晚于今天。");
        const dates=[];
        for (let t=start.valueAsNumber;t<=end.valueAsNumber;t+=86400000)
          dates.push(new Date(t).toISOString().slice(0,10));
        if (dates.length>31) throw new Error("一次请选择 31 天以内，可分次查询。");
        const planned=[];
        for (const {source,enabled,picks,loaded} of flags.filter(f=>f.enabled.checked)) {
          const selected=source==="local"?[""]:picks.filter(p=>p.box.checked).map(p=>p.account);
          if (!loaded || !selected.length) throw new Error("请核实并勾选"+labelOf(source)+"的账号。");
          for (const account of selected) for (const day of dates)
            planned.push({source,account,day,request:crypto.randomUUID(),done:false});
        }
        if (!planned.length) throw new Error("请勾选至少一个寄件平台或归集来源。");
        return planned;
      }
      async function run(resume) {
        if (busy) return;
        if (!resume) {
          const next=buildJobs();
          if (jobs.some(j=>!j.done) && !await window.boyiAsk("仍有未完成的查询，用本次选择替换续查清单？已归集业务会保留。")) return;
          if (!await window.boyiAsk("归集到 "+root.dataset.company+"，共 "+next.length+" 个账号日？平台运费收入留空，归集后请逐票核实。")) return;
          jobs=next;
        }
        busy=true;pause=false;persist();draw();status.textContent="";
        try {
          for (const job of jobs) {
            if (job.done) continue;
            if (pause || root.dataset.bookId!==book || !dialog.open) break;
            const {source,account,day}=job;
            const local=source==="local";
            const label=labelOf(source,account)+" "+day;
            status.textContent="正在读取 "+label;lines.get(job).textContent="查询中…";
            try {
              const result=await send(base+(local?"collect":"pull"),local?{date:day,current:true}:{source,account,day},job.request);
              if (root.dataset.bookId!==book) break;
              const {total,created,duplicates,changed:changes=0,cancelled=0,conflicts,alerts=[],xinxiang=0,pending=[]}=result;
              if (result.day!==day || (!local && (source!==result.source || account!==result.account))
                || !Array.isArray(conflicts) || !Array.isArray(alerts)
                || !Array.isArray(pending) || ![total,created,duplicates,changes,cancelled,xinxiang].every(n=>Number.isInteger(n)&&n>=0)
                || total!==created+duplicates+changes+cancelled+conflicts.length+xinxiang+pending.length)
                throw new Error("日期、账号或数量校验未通过，请核对后续查。");
              job.done=changed=true;job.failed=false;
              job.counts={total,created,duplicates,changed:changes,cancelled,xinxiang,pending:pending.length,conflicts:conflicts.length,alerts:alerts.length};
              job.message=[countText(job.counts,job.source),conflicts.length?"请核对 "+conflicts.join("、"):"",
                ...[...pending,...alerts].map(alert=>alert.number+" "+alert.reason)].filter(Boolean).join(" · ");
            } catch (err) {
              job.failed=true;job.message="未完成 · "+err.message;
            }
            const line=lines.get(job);
            line.textContent=job.message;line.classList.toggle("finance-problem",Boolean(job.failed));
            persist();
          }
          const left=jobs.filter(j=>!j.done).length;
          status.textContent=left?"仍有 "+left+" 项未完成，已保留进度。":
            (jobs.some(j=>j.counts?.pending || j.counts?.alerts || j.counts?.conflicts)?"查询已结束，请核对清单中的变更和异常。":"所选范围已核对完成。");
          if (jobs.some(j=>j.day.slice(0,7)!==jobs[0].day.slice(0,7)))
            status.textContent+=" 跨月结果请分别切换会计期间查看。";
        } finally {busy=false;draw();}
      }
      const startBtn=action("开始归集",()=>run(false),true,status);
      const stop=action("本日结束后暂停",()=>{pause=true;status.textContent="正在完成当前查询…";},false,status);
      const retry=action("续查未完成",()=>run(true),false,status);
      const view=action("查看开单表",()=>{if (!busy) dialog.close();});
      const content=modal("按范围拉取寄件",[bar(start.wrap,end.wrap),info,sources,bar(startBtn,stop,retry,view),
        status,caption,batches],null,null,opener);
      const dialog=content.closest("dialog");dialog.classList.add("fo-wide");
      dialog.addEventListener("cancel",e=>{if (busy) {e.preventDefault();pause=true;}});
      dialog.querySelector("header button").addEventListener("click",event=>{
        if (busy) {event.stopImmediatePropagation();pause=true;status.textContent="正在读取当前账号日，完成后可关闭。";}
      },true);
      dialog.addEventListener("close",()=>{
        if (!changed || book!==root.dataset.bookId) return;
        const dates=jobs.filter(j=>j.done).map(j=>j.day).sort();
        if (dates.length) setView(dates[0],dates.at(-1)).catch(err=>api.say(err.message));
      });
      try {
        const stored=JSON.parse(sessionStorage.getItem(cacheKey)||"[]");
        if (Array.isArray(stored) && stored.every(j=>j && typeof j.day==="string" && typeof j.request==="string"
          && flags.some(f=>f.source===j.source) && typeof j.account==="string" && (!j.done || j.counts))) jobs=stored;
      } catch {status.textContent="无法读取上次查询进度，请重新选择范围。";}
      draw();
      // Refresh names for restored progress without selecting accounts or replaying day pulls.
      const restored=new Set(jobs.map(job=>job.source));
      for (const entry of flags) if (!entry.loaded && restored.has(entry.source)) entry.load();
    }
    const fields={sender_name:"寄件人",sender_phone:"寄件电话",sender_address:"寄件地址",receiver_name:"收件人",
      receiver_phone:"收件电话",receiver_address:"收件地址",destination_site:"目的网点",goods_name_lines:"货物",
      quantity_lines:"件数",package_type_lines:"包装",weight_kg:"重量（公斤）",volume_m3:"体积（立方米）",delivery_method:"派送方式"};
    function paperForm(pages=[]) {
      const rows=[], preface=note(pages.length?"一张原图录一票。识别内容需逐票核对，运费只作提示，确认发货时可留空。":"手工增行可先录单号和日期，原件可在开单行补传。");
      const host=el("div",null,"finance-stack fo-paper");
      const warning=note("");
      const engine=control("识别引擎",{"":"选择已配置的引擎"},"");
      let running=false;
      const defaults=state.day||api.periodDate();
      function add(page) {
        const box=el("section",null,"fo-ticket");
        const heading=el("strong",page?.file_name||"手写单");
        const pick=check("已核对 "+(page?.file_name||"手写单"));
        const label=el("label","已核对","finance-check");label.prepend(pick);
        const own=control("手写单号"),day=date("开单日",defaults),customer=control("客户");
        const mode=control("结算方式",{spot:"现结",monthly:"月结"},"spot");
        const quote=control("暂定运费（元）");quote.inputMode="decimal";
        const memo=control("备注");memo.maxLength=500;
        const channel=control("走货渠道",{pending:"待匹配",line:"专线"},"pending");
        const carrier=control("专线承运商");
        const method=control("暂定价依据",{"":"待核实",contract:"合同价",estimate:"估价",negotiation:"议价"});
        const extra={};
        for (const [key,title] of Object.entries(fields)) {
          const input=control(title);
          if (key.endsWith("_lines")) {
            const multi=el("textarea",null,"review-input");multi.rows=2;multi.setAttribute("aria-label",title);
            multi.wrap=input.wrap;input.replaceWith(multi);
            extra[key]=multi;
          } else extra[key]=input;
        }
        const head=bar(heading,el("span",null,"finance-spacer"),label);
        const hint=note("");
        const data={page,box,own,day,customer,mode,quote,method,memo,channel,carrier,extra,hint,pick};
        rows.push(data);
        if (page) head.append(action("对照原件",()=>api.viewScan("order",page),false,hint),
          action("识别本票",()=>recognize([data]),false,hint));
        head.append(action("移出",()=>{
          if (running) return;
          rows.splice(rows.indexOf(data),1);box.remove();
        }));
        box.append(head,hint,bar(own.wrap,day.wrap,customer.wrap,mode.wrap,quote.wrap,method.wrap,channel.wrap,carrier.wrap,memo.wrap),
          disclosure("收寄信息与货物",bar(...Object.values(extra).map(v=>v.wrap))));
        host.append(box);
        box.oninput=event=>{if (event.target!==pick) pick.checked=false;};
        return data;
      }
      async function recognize(selected) {
        if (running) return;
        const name=engine.value;
        if (!name) throw new Error("请先选择已配置的识别引擎，或对照原图手工录入。");
        if (!selected.length) throw new Error("没有可识别的手写单。");
        running=true;engine.disabled=true;
        try {
          for (const [i,row] of selected.entries()) {
            if (!row.box.isConnected) break;
            row.hint.textContent="识别中 "+(i+1)+" / "+selected.length;
            try {
              const result=await send("/finance/scans/paper",{...api.scanItems([row.page])[0],engine:name});
              if (!row.box.isConnected) break;
              if (!row.own.value) row.own.value=result.number_candidate||"";
              for (const [key,item] of Object.entries(row.extra)) if (!item.value && result.fields[key]) item.value=result.fields[key];
              row.pick.checked=false;
              row.hint.textContent=(result.model||"识别完成")+" · "+(result.freight_candidate?
                "客户运费候选 "+result.freight_candidate+" 元，核实后填写":"运费待人工核实")+
                (result.needs_review?" · 请重点核对模糊字段":"")+" · 已保留先前填写的内容";
              row.box.querySelector("details").open=true;
            } catch (err) {row.hint.textContent=err.message;}
          }
        } finally {running=false;engine.disabled=false;}
      }
      function append() {
        if (rows.length>=500) throw new Error("一批最多录入 500 票。");
        add().own.focus();
      }
      const tools=bar(action("新增一行",append,false,warning));
      if (pages.length) {
        tools.prepend(engine.wrap,action("批量识别",()=>recognize(rows.filter(r=>r.page)),false,warning));
        pages.forEach(add);
        send("/finance/scans/paper",{}).then(({engines})=>{
          const valid=engines.filter(e=>e.configured);
          for (const e of valid) engine.add(new Option(e.model,e.engine));
          if (valid.length===1) engine.value=valid[0].engine;
          if (!valid.length) warning.textContent="当前没有已配置的引擎，请对照原图录入。";
        }).catch(err=>{warning.textContent=err.message;});
      } else add();
      const panel=modal(pages.length?"核对手写单":"新增手写单",[preface,tools,warning,host],"录入待确认",async()=>{
        if (running) throw new Error("请等待本轮识别完成。");
        if (!rows.length || rows.length>500) throw new Error("请保留 1 至 500 票手写单。");
        const records=rows.map((r,i)=>{
          if (!r.own.value.trim() || !r.day.value || !r.pick.checked) {
            throw new Error("第 "+(i+1)+" 票请填写单号、开单日并勾选已核对。");
          }
          const data={origin:"paper",own_no:r.own.value.trim(),open_date:r.day.value,customer:r.customer.value.trim(),
            order_note:r.memo.value.trim(),channel:r.channel.value,settlement_type:r.mode.value,quoted_price:r.quote.value.trim(),
            price_basis:r.method.value,carrier:r.carrier.value.trim()};
          for (const [key,input] of Object.entries(r.extra)) if (input.value.trim()) data[key]=input.value.trim();
          if (r.page) data.scan_items=api.scanItems([r.page]);
          return data;
        });
        if (new Set(records.map(r=>r.own_no)).size!==records.length) throw new Error("本批手写单号重复，请核实后提交。");
        const saved=await send(base+"orders",{rows:records});
        const dates=records.map(r=>r.open_date).sort();
        await setView(dates[0],dates.at(-1));
        api.say("已录入 "+(records.length-saved.duplicates)+" 票待确认，重复 "+saved.duplicates+" 票。");
      });
      panel.closest("dialog").classList.add("fo-wide");
      host.onkeydown=e=>{
        if (e.key!=="Enter" || e.isComposing || !e.target.matches("input:not([type=date])")) return;
        e.preventDefault();
        const next=rows[rows.findIndex(r=>r.box.contains(e.target))+1];
        if (next) next.own.focus();
        else if (!pages.length && rows.length<500) append();
      };
    }
    function tools() {
      const pull=action("拉取寄件",()=>chooseSources(pull),true);
      const capture=bar(pull,
        action("扫描手写单",()=>api.openScans({area:"order",paper:true,label:"手写单",select:paperForm})),
        action("新增手写单",()=>paperForm()),action("附件暂存区",()=>api.openScans({area:"order"})));
      capture.classList.add("fo-capture");
      return capture;
    }
    return {tools,chooseSources,paperForm};
  };
})();
