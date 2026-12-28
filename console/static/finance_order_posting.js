// The server rebuilds and balances every preview on submission. One stable request per voucher.
(() => {
  "use strict";
  const main=document.querySelector(".main-content:not([hidden])")||document;
  const root=main.querySelector("[data-finance-ledger]"),api=root?.financeApi;
  if (!api || api.installOrderPosting) return;
  api.installOrderPosting=ui=>{
    const {el,bar,note,action,control,check,table,modal,channels,month,refresh,disclosure,num,pair,partySelect,toggle,fmt}=ui;
    const {get,send,units}=api;
    const base="/finance/imports/";
    const labels={revenue:"开单收入",cost:"运输成本",revenue_delta:"收入差额",cost_delta:"成本差额"};
    const currentKey=()=>"finance:journal:"+root.dataset.userId+":"+root.dataset.bookId;
    const eligible=(r,kind)=>r.dispatch_status==="confirmed" && !r.source_alert && !r.posted[kind]
      && units(r[kind])>0n && (!r.issue || kind==="revenue" && (r.issue==="费用明细发生变化" || r.issue==="费用已变更，需要重新核对"));
    const slice=(items,n)=>Array.from({length:Math.ceil(items.length/n)},(_,i)=>items.slice(i*n,i*n+n));
    const idOf=row=>({id:row.id,revision:row.revision});
    function retained() {
      try {return JSON.parse(sessionStorage.getItem(currentKey())||"[]");} catch {return [];}
    }
    function remember(value) {
      try {sessionStorage.setItem(currentKey(),JSON.stringify(value));}
      catch {api.say("浏览器无法保存此次制证进度。请保持页面打开并在入账后核对导入记录。");}
    }
    async function unresolved() {
      const pending=retained(), results=[];
      for (const entry of pending) {
        const response=await send(base+"results",entry);
        const successes=entry.digests.map(d=>response[d]).filter(Boolean);
        results.push("已确认 "+successes.length+" / "+entry.digests.length+" 张"+
          (successes.length?" · "+successes.map(x=>x.voucher_no).join("、"):""));
      }
      return results;
    }
    async function orders(rows,preferred,after) {
      return panel(rows,preferred,false,after);
    }
    async function adjustments(items) {
      const list=items||await get(base+"adjustments?month="+month.value);
      if (!list.length) throw new Error("当前会计期间没有待制证的差额。");
      const rows=list.map(r=>({...r,kind:r.kind.endsWith("_delta")?r.kind:r.kind+"_delta"}));
      return panel(rows,rows[0].kind,true);
    }
    async function panel(input,preferred,delta,after) {
      const book=root.dataset.bookId;
      const [accounts,parties,projects]=await Promise.all([api.loadAccounts(),api.loadParties(),api.loadProjects()]);
      if (root.dataset.bookId!==book) return;
      const kinds=delta?["revenue_delta","cost_delta"]:["revenue","cost"];
      const records=kind=>input.filter(r=>delta?r.kind===kind && !r.complete:eligible(r,kind));
      const options=Object.fromEntries(kinds.map(kind=>[kind,labels[kind]+" · "+records(kind).length+" 笔"]));
      const first=preferred||kinds.find(kind=>records(kind).length)||kinds[0];
      const category=control("制证内容",options,first);
      const grouping=control("生成方式",{party:"按日与往来对象",day:"同日汇总",individual:"逐票生成"},"party");
      const view=el("div",null,"finance-stack fo-post-options"), preview=el("div",null,"finance-stack fo-previews");
      const summary=note(""),message=note(""),progress=note("");
      message.setAttribute("role","status");progress.setAttribute("role","status");
      let generation=0,rows=[],parts=[],common={},active=false,successes=0;
      const top=bar(category.wrap,grouping.wrap);
      const previewBtn=action("预览凭证",prepare,true,message);
      const chooseAll=action("全选可入账",()=>{for(const r of rows) if (!r.check.disabled) r.check.checked=true;invalidate();});
      const buttons=bar(chooseAll,previewBtn,message);
      const commit=action("确认所选入账",()=>commitAll(parts.filter(p=>p.box.checked)),true,progress);
      const confirmBar=bar(commit,action("全选未入账",()=>{
        for (const part of parts) if (!part.finished && !part.stale) part.box.checked=true;
        totals();
      }),progress);
      confirmBar.hidden=true;
      const problem=note("");
      const verify=action("核查上次提交",async()=>{
        const replies=await unresolved();
        problem.textContent=replies.length?replies.join(" / ")+"。请核对导入记录，未入账的业务可重新预览。":"没有未核实的批次。";
        remember([]);verify.hidden=true;
      },false,problem);
      verify.hidden=!retained().length;
      if (!verify.hidden) problem.textContent="上次提交结果待核查，请先查证。";
      const content=modal(delta?"差额制证":"开单批量制证",[top,summary,bar(verify,problem),view,buttons,confirmBar,preview]);
      const dialog=content.closest("dialog");
      dialog.classList.add("fo-wide");
      const close=dialog.querySelector("header button");
      dialog.addEventListener("cancel",event=>{if (active) event.preventDefault();});
      dialog.addEventListener("close",()=>{
        if (!successes) return;
        const reload=after||((root.dataset.area==="orders")?refresh:ui.refreshImports);
        Promise.resolve(reload()).catch(err=>api.say(err.message));
      });
      function live() {return dialog.open && book===root.dataset.bookId && dialog.isConnected;}
      function invalidate() {
        if (active) return;
        ++generation;parts=[];preview.replaceChildren();confirmBar.hidden=true;
        message.textContent="已选 "+rows.filter(x=>x.check.checked).length+" 笔";
      }
      function setup() {
        view.replaceChildren();rows=[];
        const kind=category.value, income=kind.startsWith("revenue");
        grouping.options[0].textContent=income?"日期和客户合并":"日期和平台账号或承运商合并";
        const sources=records(kind);
        summary.textContent=delta?"沿用原凭证的科目及往来信息，按差额日期记入开放期间。":
          "本次 "+input.length+" 票，符合"+labels[kind]+"条件 "+sources.length+" 票。未确认、有异常、已入账或零金额的项目不重复制证。";
        const accountChoice=(label,types,selected)=>{
          const valid=accounts.filter(a=>a.is_active && !a.is_group && !a.frozen && types.includes(a.account_type));
          return control(label,{"":"请选择科目",...Object.fromEntries(valid.map(a=>[a.code,api.accountLabel(a)]))},selected);
        };
        const party=partySelect(income?"统一客户":"统一成本往来单位",parties);
        const fill=action("填入未指定行",()=>{
          if (!party.value) throw new Error("请先选择往来单位。");
          for (const row of rows) if (row.check.checked && !row.party.value && !row.party.disabled) row.party.value=party.value;
          invalidate();
        },false,message);
        if (!delta) {
          common={debit:accountChoice("借方科目",income?["receivable"]:["cost","expense"],income?"112203":"540101"),
            credit:accountChoice("贷方科目",income?["income"]:["payable","cash","bank","fund"],income?"500101":"220202"),
            site_code:control("网点"),business_line:control("业务线"),
            project_id:control("项目",{"":"未指定",...Object.fromEntries(projects.filter(p=>p.is_active).map(p=>[p.id,p.name]))},"")};
          view.append(bar(common.debit.wrap,common.credit.wrap,party.wrap,fill),
            disclosure("辅助信息",bar(common.project_id.wrap,common.site_code.wrap,common.business_line.wrap)));
        }
        const work=el("div",null,"finance-stack fo-results");
        view.append(work);
        const line=table(work,["选择","入账日","原始运单","金额",delta?"原凭证与更正依据":"往来单位","原件"]);
        for (const r of sources) {
          const tag=r.own_no||"业务 #"+r.order_id;
          const box=check("选择 "+tag);box.checked=true;
          const assigned=income?r.customer_party_id:r.cost_party_id;
          const reference=delta?pair(r.voucher_no||"原凭证 #"+(r.original_voucher||"待核"),r.reason):partySelect("往来单位 "+tag,parties,
            assigned||(!income?r.mapped_party_id:null));
          if (assigned) reference.disabled=true;
          const proof=action("查看",()=>api.openScans({area:"order",target:{id:delta?r.order_id:r.id,label:tag},readOnly:true}));
          const when=delta?r.posting_date:r[kind+"_date"]||r.open_date;
          line(box,when,pair(tag,income?r.customer:[channels[r.channel],r.carrier||r.provider_account].filter(Boolean).join(" · ")),
            api.exactMoney(delta?r.amount:r[kind]),reference,proof);
          rows.push({r,check:box,party:reference});
        }
        if (!sources.length) work.replaceChildren(note("没有符合条件的来源，请先核对发货及金额，或切换制证内容。"));
        previewBtn.disabled=!sources.length;chooseAll.disabled=!sources.length;invalidate();
      }
      function selected() {
        return rows.filter(x=>x.check.checked).map(({r,party})=>{
          const item=idOf(r);
          if (!delta) {
            for (const [key,input] of Object.entries(common)) if (input.value)
              item[key]=key.endsWith("_id")?Number(input.value):input.value;
            if (party.value) item.party_id=Number(party.value);
            if (!item.debit || !item.credit) throw new Error("请先选择借贷科目。");
            if ((!item.party_id && category.value==="revenue") ||
               (!item.party_id && accounts.some(a=>[item.debit,item.credit].includes(a.code) && a.requires_party)))
              throw new Error(r.own_no+" 请指定往来单位。");
          }
          return item;
        });
      }
      function totals() {
        const selected=parts.filter(p=>p.box.checked && !p.finished && !p.stale);
        const sum=selected.reduce((n,p)=>n+p.total,0n);
        progress.textContent="共 "+parts.length+" 张 · 勾选 "+selected.length+" 张 · 借贷各 "+fmt(sum)+
          " 元 · 成功 "+parts.filter(p=>p.finished).length+" 张 · 待处理 "+parts.filter(p=>p.error && !p.finished).length+" 张";
        commit.disabled=active || !selected.length;
      }
      function render() {
        preview.replaceChildren();confirmBar.hidden=false;
        const partyNames=new Map(parties.map(p=>[p.id,p.name+" #"+p.id]));
        for (const [idx,part] of parts.entries()) {
          const v=part.data.voucher;
          const card=el("section",null,"fo-ticket");
          const details=el("div",null,"finance-stack");
          const info=note("");
          const check=toggle("第 "+(idx+1)+" 张",true);
          const single=action("确认本张入账",()=>commitAll([part]),false,info);
          part.box=check;part.single=single;part.info=info;
          check.onchange=totals;
          const caption=note(part.data.day+" · "+v.summary+" · "+part.data.items.length+" 票 / "+v.lines.length+" 行 · 借贷各 "+fmt(part.total));
          const head=bar(check.wrap,caption,single);
          const more=disclosure("核对分录",details);
          const populate=()=>{
            if (details.childNodes.length) return;
            const line=table(details,["序号","科目","往来单位","摘要与单号","借方","贷方"]);
            for (const x of v.lines) line(x.line_no,pair(x.account_code,accounts.find(a=>a.code===x.account_code)?.name),
              x.party_id?(partyNames.get(x.party_id)||"#"+x.party_id):"—",pair(x.summary,x.waybill_no),
              api.exactMoney(x.debit),api.exactMoney(x.credit));
          };
          more.ontoggle=()=>{if (more.open) populate();};
          if (idx===0) {populate();more.open=true;}
          card.append(head,info,more);preview.append(card);
        }
        totals();
        confirmBar.scrollIntoView({block:"nearest"});
      }
      function lock(value) {
        active=value;top.inert=view.inert=buttons.inert=preview.inert=confirmBar.inert=close.disabled=value;
      }
      async function prepare() {
        if (active) return;
        if (!verify.hidden) throw new Error("请先核查上次提交。");
        invalidate();
        const requested=selected(),kind=category.value;
        if (!requested.length) throw new Error("请选择可制证的运单。");
        const epoch=generation, seen=new Set();
        lock(true);
        try {
          for (const items of slice(requested,500)) {
            if (!live() || epoch!==generation) return;
            message.textContent="正在复核 "+(seen.size+1)+" 至 "+(seen.size+items.length)+" 笔…";
            const result=await send(base+"preview",{kind,items,group_by:grouping.value});
            if (!Array.isArray(result) || !result.length) throw new Error("未返回可确认的预览。");
            const request=crypto.randomUUID();
            for (const part of result) {
              const lines=part.voucher?.lines;
              if (part.kind!==kind || !part.digest || !part.items?.length || !Array.isArray(lines) || !lines.length || lines.length>200)
                throw new Error("凭证预览的来源、校验或分录数异常。");
              for (const item of part.items) {
                if (seen.has(item.id) || !items.some(x=>x.id===item.id && x.revision===item.revision))
                  throw new Error("预览的业务有重复或版本不一致。");
                seen.add(item.id);
              }
              const sum=key=>lines.reduce((n,x)=>{
                const value=units(x[key]);
                if (value==null) throw new Error("分录金额不完整。");
                return n+value;
              },0n);
              const total=sum("debit");
              if (total<=0n || total!==sum("credit")) throw new Error("借贷金额未配平。");
              parts.push({data:part,total,request});
            }
          }
          if (!live() || epoch!==generation) return;
          if (requested.length!==seen.size) throw new Error("预览来源数与勾选数不一致。");
          message.textContent="已核对 "+seen.size+" 笔来源。入账后为未审核。";
          render();
        } finally {lock(false);if (parts[0]?.box) totals();}
      }
      function resultFor(part,result) {
        if (result?.voucher_no && result.id && result.status==="submitted") {
          if (!part.finished) successes++;
          part.finished=true;part.box.checked=false;part.box.disabled=true;part.single.disabled=true;
          part.single.hidden=true;
          part.info.replaceChildren(action(result.voucher_no+" · 未审核",()=>api.openVoucher(result.id)));
          for (const item of part.data.items) {
            const entry=rows.find(x=>x.r.id===item.id);
            if (!entry) continue;
            entry.check.checked=false;entry.check.disabled=true;
            if (delta) entry.r.complete=true;
            else entry.r.posted[category.value]=result.id;
          }
        } else {
          part.error=result?.error||"未查到成功记录，请核对后再提交。";
          part.info.textContent=part.error;part.info.classList.add("finance-problem");
          part.stale=Boolean(result?.code);
          if (part.stale) {
            part.info.textContent+=" 纠正后请重新预览。";
            part.box.checked=false;part.box.disabled=true;part.single.hidden=true;
          }
        }
      }
      async function commitAll(list) {
        if (active || !live()) return;
        const pending=list.filter(p=>!p.finished && !p.stale);
        if(!pending.length) return;
        if (!verify.hidden) throw new Error("请先核查上次提交结果。");
        if (!await window.boyiAsk("确认将所选 "+pending.length+" 张凭证记入 "+root.dataset.company+"？入账后仍需审核。")) return;
        if (!live()) return;
        lock(true);
        try {
          for (const id of new Set(pending.map(p=>p.request))) {
            const group=pending.filter(p=>p.request===id);
            for (const batch of slice(group,50)) {
              if (!live()) return;
              const digests=batch.map(p=>p.data.digest);
              const inquiry={batch_id:id,digests};
              remember([inquiry]);
              const data=batch.map(({data:p})=>({kind:p.kind,items:p.items,digest:p.digest,group_by:p.group_by}));
              try {
                const result=await send(base+"commit-batch",{parts:data},id);
                if(result.batch_id!==id || result.results?.length!==batch.length || !result.results.every((r,i)=>r.digest===digests[i]))
                  throw new Error("回执与预览不匹配。");
                batch.forEach((part,i)=>resultFor(part,result.results[i]));
              } catch {
                problem.textContent="提交结果未明，正在按批次复查…";
                try {
                  const actual=await send(base+"results",inquiry);
                  for (const part of batch) resultFor(part,actual[part.data.digest]);
                  problem.textContent="已按批次复查。未查到回执的凭证可按原批次重试。";
                } catch {
                  verify.hidden=false;
                  problem.textContent="提交结果仍待核查，已停止后续提交。请恢复连接后核查上次提交。";
                  return;
                }
              }
              remember([]);totals();
            }
          }
        } finally {
          if (successes) api.invalidateReports("/finance/vouchers");
          lock(false);totals();
        }
      }
      category.onchange=setup;grouping.onchange=invalidate;
      view.oninput=view.onchange=invalidate;
      setup();
    }
    return {orders,adjustments,eligible};
  };
})();
