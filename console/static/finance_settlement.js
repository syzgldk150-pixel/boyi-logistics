// Settlement prices and actual receipts have independent dates and authorization.
(() => {
  "use strict";
  const main=document.querySelector(".main-content:not([hidden])")||document;
  const root=main.querySelector("[data-finance-ledger]"), api=root?.financeApi;
  if(!api || api.installSettlement) return;
  api.installSettlement=ui=>{
    const {el,bar,note,action,control,table,modal,accounting,month,refresh,disclosure,num,pair,partySelect,toggle,fmt}=ui;
    const {get,send,today,units}=api;
    const base="/finance/statements";
    const moneyInput=(label,value)=>{
      const display=value==null?value:String(value).replace(/(\.\d{2})00$/,"$1");
      const input=control(label,null,display);input.inputMode="decimal";return input;
    };
    const positive=value=>value!=null && units(value)>0n;
    const date=(name,value=today())=>control(name,null,value,"date");
    const cashier=()=>api.canManage && ["admin","cashier"].includes(root.dataset.role);
    const decimal=amount=>(amount/10000n)+"."+String(amount%10000n).padStart(4,"0").slice(0,2);
    function payments(direction,cid,optional=false) {
      const isIn=direction==="in", caption=isIn?"收款":"退款";
      const host=el("section",null,"finance-stack fo-receipt");
      const mode=control("办理方式",{...(optional?{none:"先确认结算金额"}:{}),existing:"关联已有"+caption,
        ...(cashier()?{create:isIn?"登记实际收款":"登记已退款"}:{})},optional?"none":"existing");
      const when=control("流水月份",null,today().slice(0,7),"month");
      const choice=control("已有出纳登记",{"":"请选择流水"},"");
      const existing=bar(when.wrap,choice.wrap);
      const fund=control("资金账户",{"":"请选择账户"},"");
      const category=control("收支类别",{"":"请选择应收类别"},"");
      const summary=control("收付摘要");
      const amount=moneyInput("实际"+caption+"金额");
      const day=date("实际"+caption+"日");
      const actual=toggle(isIn?"已核实实际到账且未重复登记":"已实际退款且未重复登记");
      const create=bar(day.wrap,fund.wrap,category.wrap,amount.wrap,summary.wrap,actual.wrap);
      const partial=toggle("明确为部分"+caption+"，按下表分配");
      const info=note(""),warning=note("");
      const hint=note(isIn?"已议价结清请先填最终结算价。原因未明的到账先在出纳登记待核。":
        "请在实际退还客户后登记或关联支出。系统不发起转账，不抵作下次预收款。");
      const view=el("div",null,"finance-stack fo-results");
      const detail=el("div",null,"finance-stack");
      const total=note("");
      let entries=[],records=[],request=0,ready=false,partiesId;
      host.append(mode.wrap,detail);
      detail.append(existing,create,hint,info,warning,partial.wrap,view,total);
      const update=()=>{
        const selected=records.find(r=>String(r.id)===choice.value);
        const present=mode.value==="existing"?selected?.available_amount:amount.value;
        let sum=0n;
        for (const item of entries) {
          item.portion.disabled=!partial.checked;
          if (!partial.checked) item.portion.value=decimal(item.due);
          const value=units(item.portion.value);
          if (value==null) {total.textContent="请逐票核对分配金额。";return;}
          sum+=value;
        }
        total.textContent="本次分配 "+fmt(sum)+" 元"+(present?" · 实际可用 "+num(present)+" 元":"");
      };
      function setLines(rows) {
        view.replaceChildren();entries=[];
        const line=table(view,["运单号","结算价","已净收",isIn?"待收":"待退","本次分配",...(!isIn?["原收款"]:[])]);
        for (const row of rows) {
          const net=units(row.net_received??"0"), price=units(row.settled);
          if (net==null || price==null) throw new Error("结算价或原收款待核对。");
          const due=isIn?price-net:net-price;
          if (due<=0n) continue;
          const portion=moneyInput("分配 "+row.own_no,decimal(due));
          const original=control("原收款 "+row.own_no,{"":"请选择原收款"},"");
          const receipts=row.receipts||[];
          for (const p of receipts.filter(p=>!p.original_receipt)) {
            const returned=receipts.filter(r=>r.original_receipt===p.id).reduce((sum,r)=>sum+units(r.amount),0n);
            const available=units(p.amount)-returned;
            if(available>0n) original.add(new Option(p.posting_date+" · #"+p.registration_id+" 可退 "+fmt(available),String(p.id)));
          }
          entries.push({row,due,portion,original});
          line(row.own_no,num(row.settled),fmt(net),fmt(due),portion,...(!isIn?[original]:[]));
          portion.oninput=update;
        }
        if(!entries.length) view.replaceChildren(note("没有待"+caption+"的运单。"));
        update();
      }
      async function load() {
        const n=++request;
        ready=false;warning.textContent="";
        detail.hidden=mode.value==="none";
        existing.hidden=mode.value!=="existing";create.hidden=mode.value!=="create";
        if (detail.hidden) return;
        partiesId=Number(cid());
        if (!partiesId) {info.textContent="请先选择结算客户。";return;}
        info.textContent="正在核对收付信息…";
        try {
          if (mode.value==="existing") {
            choice.replaceChildren(new Option("请选择流水",""));
            const rows=await get("/finance/cash-registrations?month="+when.value);
            if (request!==n) return;
            records=rows.filter(r=>r.party_id===partiesId && r.direction===direction && !r.returned
              && !r.transfer_account && positive(r.available_amount));
            for (const r of records) choice.add(new Option(r.posting_date+" · #"+r.id+" · "+r.summary+" · 可用 "+num(r.available_amount),String(r.id)));
            info.textContent=records.length?"请核对出纳登记的方向、金额与原始单号。":"当月没有可关联的同客户"+caption+"登记。可切换流水月份或交出纳登记。";
          } else {
            const [bank,categories,accounts]=await Promise.all([get("/finance/cash/fund-accounts"),
              get("/finance/cash/categories"),api.loadAccounts()]);
            if(request!==n) return;
            fund.replaceChildren(new Option("请选择账户",""));
            category.replaceChildren(new Option("请选择应收类别",""));
            for (const a of bank.accounts.filter(x=>x.is_enabled))
              fund.add(new Option(a.display_name+" · "+a.account_code,a.account_code));
            const codes=new Set(accounts.filter(a=>a.is_active && !a.is_group && a.account_type==="receivable").map(a=>a.code));
            for (const c of categories.filter(c=>c.direction===direction && c.is_active && !c.is_transfer && codes.has(c.counter_account)))
              category.add(new Option(c.name+" · "+c.counter_account,String(c.id)));
            info.textContent=category.options.length>1?"实收付登记交会计复核制证。":"未设置对应的应收类别，请在账套设置中维护运费"+caption+"类别。";
          }
          ready=true;update();
        } catch(err) {if(request===n) info.textContent=err.message;}
      }
      function payload() {
        if (mode.value==="none") return null;
        if (!ready || partiesId!==Number(cid())) throw new Error("请先核对资金信息。");
        if (!entries.length) throw new Error("没有可分配的"+caption+"。");
        const value={direction,partial:partial.checked};
        if (!isIn || partial.checked) value.allocations=entries.map(({row,portion,original})=>{
          const item={id:row.order_id,amount:portion.value};
          if (!isIn && positive(portion.value)) {
            if (!original.value) throw new Error("请为 "+row.own_no+" 选择原收款。");
            item.original_receipt=Number(original.value);
          }
          return item;
        });
        if (mode.value==="existing") {
          const selected=records.find(r=>String(r.id)===choice.value);
          if (!selected) throw new Error("请选择对应的出纳登记。");
          Object.assign(value,{registration_id:selected.id,registration_revision:selected.revision});
        } else {
          if (!actual.checked) throw new Error("请先核实实际"+caption+"记录。");
          if (!fund.value || !category.value) throw new Error("请选择实际资金账户和收支类别。");
          value.actual=true;
          value.entry={posting_date:day.value,summary:summary.value.trim(),amount:amount.value.trim(),
            direction,account_code:fund.value,category_id:Number(category.value)};
        }
        return value;
      }
      mode.onchange=when.onchange=load;
      partial.onchange=choice.onchange=amount.oninput=update;
      load();
      return {host,payload,setLines,load,mode};
    }
    async function afterChange() {
      api.loaded.delete("vouchers");api.loaded.delete("imports");
      if (root.dataset.area==="orders") await refresh();
      else if (root.dataset.area==="cashier") await ui.refreshCash();
    }
    async function settle(rows) {
      if (!rows.length || rows.some(r=>r.dispatch_status!=="confirmed"))
        throw new Error("请先确认发货，再按同一客户的运单结算。");
      if (rows.length>500) throw new Error("单个结算单最多 500 票，请分批办理。");
      if (rows.some(r=>r.revenue==null && r.quoted_price==null)) throw new Error("请先补充暂定运费或核定运费。");
      const customers=new Set(rows.map(r=>r.customer_party_id||r.entries?.find(e=>e.kind==="revenue")?.party_id).filter(Boolean));
      if (customers.size>1) throw new Error("所选运单已指定不同往来单位，请分别结算。");
      const client=partySelect("结算客户",await api.loadParties(),[...customers][0]);
      client.disabled=customers.size===1;
      const when=date("实际对账日"), posting=date("拟入账日",api.periodDate());
      const reason=control("议价或更正依据");
      const revised=rows.some(r=>r.statement_id);
      const now=toggle("有差额时立即预览凭证");
      const view=el("div",null,"finance-stack fo-results");
      const priceType=control("整批调整",{discount:"按优惠金额",final_total:"按最终合计"},"discount");
      const price=moneyInput("调整金额");price.placeholder="不调整可留空";
      const line=table(view,["单号与客户","原价","本次议定价","参加整批优惠","分摊优惠","本次结算","已净收","调整后"]);
      const choices=rows.map(row=>{
        const original=row.quoted_price??row.revenue;
        const agreed=moneyInput("议定价 "+row.own_no,row.settled??(row.settlement_type==="spot"?row.revenue:null)??original);
        const include=toggle("参加 "+row.own_no);
        const discount=el("span","待计算"), settled=el("span","待计算"), balance=el("span","待计算");
        const reset=()=>{
          include.checked=!(row.price_agreed || row.price_basis==="negotiation" || units(agreed.value)!==units(original));
        };
        reset();agreed.oninput=reset;
        line(pair(row.own_no,row.customer),num(original),agreed,include,discount,settled,num(row.net_received),balance);
        return {row,agreed,include,discount,settled,balance};
      });
      const totals=note("请核实单票价格，再预览分摊。");
      const payment=payments("in",()=>client.value,true);
      const fields=el("div",null,"finance-stack");
      const hint=note("单独议价默认不参加整批优惠，可逐票勾选。整批优惠按参与票运费比例分到分。实际到账少于原价且已经谈妥时，请填写最终价。");
      if (revised) fields.append(note("本次更正保留原结算、凭证及收款记录。已收超过新价格的部分列为待退。请填写更正依据。"));
      fields.append(bar(client.wrap,when.wrap,posting.wrap,reason.wrap),hint,bar(priceType.wrap,price.wrap),view);
      let snapshot=null,epoch=0;
      const payload=()=>{
        const data={party_id:Number(client.value),settlement_date:when.value,posting_date:posting.value,
          reason:reason.value.trim(),revise:revised,
          items:choices.map(({row,agreed,include})=>({id:row.id,revision:row.revision,agreed:agreed.value,
            included:include.checked,statement_id:row.statement_id}))};
        if(price.value.trim()) data[priceType.value]=price.value.trim();
        else if(priceType.value==="final_total") throw new Error("请填写最终合计。");
        return data;
      };
      const invalidate=()=>{
        epoch++;snapshot=null;payment.host.hidden=true;
        totals.textContent="内容已变化，请重新预览分摊。";
        for (const x of choices) x.balance.textContent=x.settled.textContent=x.discount.textContent="待计算";
      };
      fields.oninput=invalidate;fields.onchange=invalidate;
      client.onchange=()=>payment.load();
      priceType.onchange=()=>{price.value="";price.placeholder=priceType.value==="discount"?"不调整可留空":"最终应收合计";};
      payment.host.hidden=true;
      const preview=action("预览分摊",async()=>{
        const n=++epoch;
        const data=payload();
        if (!data.party_id) throw new Error("请选择本次结算的客户往来单位。");
        const result=await send(base+"/preview",data);
        if (n!==epoch) return;
        if (result.lines?.length!==choices.length || !result.digest) throw new Error("预览行数或校验信息异常，请重新预览。");
        let collect=0n, refund=0n;
        const parts=[];
        for (const [index,p] of result.lines.entries()) {
          const item=choices[index], row=item.row;
          if (row.id!==p.id || row.revision!==p.revision) throw new Error("预览运单已变化，请重新查询。");
          const due=units(p.settled)-units(row.net_received??"0");
          if (due>0n) collect+=due; else refund-=due;
          item.discount.textContent=num(p.discount);item.settled.textContent=num(p.settled);
          item.balance.textContent=due<0n?"待退 "+fmt(-due):due>0n?"待收 "+fmt(due):"已结清";
          parts.push({...row,order_id:row.id,settled:p.settled});
        }
        totals.textContent="议定 "+num(result.price_total)+" · 整批优惠 "+num(result.discount)+" · 结算 "+
          num(result.total)+" · 待收 "+fmt(collect)+" · 待退 "+fmt(refund);
        payment.setLines(parts);payment.host.hidden=collect===0n;
        snapshot={data:{...data,digest:result.digest},key:crypto.randomUUID(),collect};
      },false,totals);
      const dialog=modal(revised?"更正客户结算价":"客户对账结算",[fields,bar(preview,totals),payment.host,now],
        "确认结算",async()=>{
        if (!snapshot) throw new Error("请先预览并核对本次结算。");
        const data={...snapshot.data};
        const actual=snapshot.collect>0n?payment.payload():null;
        if (actual) data.payment=actual;
        const result=await send(base+"/confirm",data,snapshot.key);
        await afterChange();
        api.say("结算单 #"+result.id+" · 已结算 "+num(result.total)+" 元"+
          (result.registration_id?" · 关联出纳登记 #"+result.registration_id:"")+
          (result.adjustments?.length?" · 待制证差额 "+result.adjustments.length+" 笔":""));
        if (now.checked && result.adjustments?.length) await ui.postings.adjustments(result.adjustments);
      }).closest("dialog");
      dialog.classList.add("fo-wide");
      const primary=dialog.querySelector("footer .primary-btn");
      payment.mode.addEventListener("change",()=>{
        primary.textContent=payment.mode.value==="none"?"确认结算":"确认结算并收款";
      });
    }
    function pay(head,rows,direction,onSaved) {
      const refund=direction==="out";
      const panel=payments(direction,()=>head.party_id);
      panel.setLines(rows);
      const key=crypto.randomUUID();
      const title=refund?"登记已退款":"收款并结清";
      const content=modal(head.customer+" · "+(refund?"退款":"收款"),[note("结算单 #"+head.id+" · "+
        rows.length+" 票，按实际资金流水分配。"),panel.host],
        title,async()=>{
          const data={...panel.payload(),items:rows.map(x=>({id:x.order_id,revision:x.revision}))};
          const result=await send(base+"/payment",data,key);
          await onSaved();
          await afterChange();
          api.say("已关联出纳登记 #"+result.registration_id+" · "+num(result.amount)+" 元，仍须核对制证和核销。");
        });
      const primary=content.querySelector("footer .primary-btn");
      panel.host.addEventListener("change",()=>{
        const partial=panel.host.querySelector("input[aria-label^='明确为部分']");
        primary.textContent=partial?.checked?(refund?"确认部分退款":"确认部分收款"):title;
      });
    }
    async function list() {
      const view=el("div",null,"finance-stack fo-results");
      const period=control("业务月份",null,month.value,"month");
      const query=control("客户或运单号",null,"","search");
      const state=control("收付状态",{"":"全部",in:"待收款",out:"待退款",done:"已结清",history:"含已更正记录"},"");
      let heads=[],epoch=0;
      const totals=note("");
      const draw=()=>{
        view.replaceChildren();
        const filter=query.value.trim();
        let visible=0,collect=0n,returns=0n;
        for (const head of heads) {
          if (filter && !head.customer.includes(filter) && !head.lines.some(x=>x.own_no.includes(filter))) continue;
          const active=head.lines.filter(x=>x.active);
          const incoming=active.filter(x=>positive(x.outstanding)),out=active.filter(x=>positive(x.refund_due));
          if ((!active.length && state.value!=="history") || (state.value==="in" && !incoming.length)
            || (state.value==="out" && !out.length) || (state.value==="done" && (out.length || incoming.length))) continue;
          visible++;
          const due=incoming.reduce((n,x)=>n+units(x.outstanding),0n);
          const refund=out.reduce((n,x)=>n+units(x.refund_due),0n);
          collect+=due;returns+=refund;
          const header=bar(el("strong",head.customer+" · #"+head.id),
            note(head.settlement_date+" · 原结算 "+num(head.total)+" · 待收 "+fmt(due)+" · 待退 "+fmt(refund)));
          if (accounting()) header.append(api.scanButton("statement",{id:head.id,label:head.customer+" 结算单 #"+head.id}));
          if (cashier()) {
            if (incoming.length) header.append(action("收款",()=>pay(head,incoming,"in",load),true));
            if (out.length) header.append(action("登记退款",()=>pay(head,out,"out",load)));
          }
          const tableHost=el("div",null,"finance-stack");
          const line=table(tableHost,["运单号","原价","议定价","优惠","结算价","净收","待收","待退","登记记录"]);
          for (const x of head.lines) {
            const records=(x.receipts||[]).map(r=>r.posting_date+" · "+(r.original_receipt?"退":"收")+num(r.amount)+" · #"+r.registration_id);
            line(x.own_no,num(x.original),num(x.agreed),num(x.discount),num(x.settled),
              num(x.net_received),num(x.outstanding),num(x.refund_due),x.active?(records.join(" / ")||"—"):"已更正");
          }
          const panel=disclosure("结算明细 "+head.lines.length+" 票"+(head.reason?" · "+head.reason:""),tableHost);
          panel.open=Boolean(filter || visible===1);
          const section=el("section",null,"fo-ticket");section.append(header,panel);view.append(section);
        }
        totals.textContent=visible?"共 "+visible+" 张 · 待收 "+fmt(collect)+" 元 · 待退 "+fmt(returns)+" 元":"当前条件下没有结算单。";
      };
      async function load() {
        const version=++epoch;
        view.replaceChildren();totals.textContent="正在核对客户结算单…";
        try {
          const rows=await get(base+"?month="+period.value);
          if (version===epoch) {heads=rows;draw();}
        } catch(err) {if (version===epoch) {heads=[];totals.textContent=err.message;}}
      }
      period.onchange=load;state.onchange=query.oninput=draw;
      const content=modal("客户结算单",[bar(period.wrap,query.wrap,state.wrap,action("刷新",load)),totals,view]);
      content.closest("dialog").classList.add("fo-wide");
      await load();
    }
    return {settle,list};
  };
})();
