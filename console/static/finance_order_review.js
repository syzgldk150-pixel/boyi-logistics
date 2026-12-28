// Operator review, manual matching and reversible corrections on a single shipment.
(() => {
  "use strict";
  const main=document.querySelector(".main-content:not([hidden])")||document;
  const root=main.querySelector("[data-finance-ledger]"), api=root?.financeApi;
  if (!api || api.installOrderReview) return;
  api.installOrderReview=ui=>{
    const {el,bar,note,action,control,check,table,modal,channels,accounting,state,month,
      refresh,disclosure,num,pair,partySelect,toggle}=ui;
    const {send,get}=api;
    const base="/finance/business/";
    const identity=({id,revision})=>({id,revision});
    const platforms=["best","ronghui","yunda"];
    const isPlatform=r=>platforms.includes(r.origin);
    const methods={"":"待核实",contract:"合同价",negotiation:"单独议价",estimate:"估价"};
    const terms={spot:"现结",monthly:"月结"};
    const sources={paper:"手写",boyi:"博益",line:"专线",best:"百世",yunda:"韵达",ronghui:"融辉"};
    const ticket=r=>({...identity(r),label:r.own_no+" · "+r.open_date});
    const amount=(title,value="")=>{
      const input=control(title,null,value??"");
      input.inputMode="decimal";input.autocomplete="off";
      return input;
    };
    const amountHint=r=>isPlatform(r)?"":(r.raw.revenue??r.raw.freight_fee??"");
    async function save(op,payload) {
      const result=await send(base+op,payload);
      await refresh();
      return result;
    }
    function corrections(result,now) {
      if (!result?.adjustments?.length) return;
      api.say("已登记 "+result.adjustments.length+" 笔待制证差额，历史凭证未改动。");
      if (now) ui.postings.adjustments(result.adjustments);
    }
    function evidence(r) {
      const info=r.bound?.details||r.raw;
      return [r.open_date,sources[r.origin]||"",r.provider_account,r.customer,
        info.receiver_name,info.receiver_phone,info.destination_site||info.receiver_address,
        info.quantity_lines?info.quantity_lines+" 件":""].filter(Boolean).join(" · ");
    }
    function shortcut(row) {
      const item=api.scanButton("order",ticket(row),row.scan_count?"附件 "+row.scan_count:"附件",refresh);
      item.title="上传或查看 "+row.own_no+" 的原件";
      return item;
    }
    async function edit(r,opener) {
      const memo=control("备注",null,r.order_note);memo.maxLength=500;
      const fields=[note(evidence(r)),memo];
      const customer=control("客户",null,r.customer);
      const service=control("服务完成日",null,r.service_day,"date");
      const mode=control("结算方式",terms,r.settlement_type||"spot");
      const basis=control("暂定价依据",methods,r.price_basis||"");
      const quote=amount("暂定运费",r.quoted_price);
      const channel=control("走货渠道",{pending:"待匹配",line:"专线"},r.channel);
      const carrier=control("专线承运商",null,r.carrier);
      const ownChannel=!platforms.includes(r.channel);
      const allow=accounting() || r.dispatch_status==="pending";
      let client,provider,parties;
      const remember=toggle("记住该客户的结算方式和暂定价依据");
      if (allow) {
        if (accounting()) {
          parties=await api.loadParties();
          client=partySelect("客户往来单位",parties,r.customer_party_id);
          provider=partySelect("成本往来单位",parties,r.cost_party_id);
          client.onchange=()=>{
            const party=parties.find(p=>p.id===Number(client.value));
            if (party?.order_terms) {
              mode.value=party.order_terms;
              basis.value=party.order_price_basis||"";
            }
            remember.checked=false;
          };
          fields.push(client,provider,remember);
        }
        fields.push(customer,service,mode,quote,basis);
        if (ownChannel) fields.push(channel,carrier);
        fields.push(note("更改专线渠道或承运商后需重新核实运输成本。平台渠道请使用人工匹配。"));
      }
      modal(r.own_no+" · 修改资料",fields,"保存修改",async()=>{
        const data={...identity(r),order_note:memo.value};
        if (allow) {
          Object.assign(data,{customer:customer.value,service_day:service.value,settlement_type:mode.value,
            price_basis:basis.value,quoted_price:quote.value,clear_quote:!quote.value && r.quoted_price!=null});
          if (client) Object.assign(data,{customer_party_id:client.value,cost_party_id:provider.value});
          if (remember.checked) {
            const party=parties.find(p=>p.id===Number(client.value));
            if (!party) throw new Error("请选择需要记住定价方式的客户。");
            Object.assign(data,{remember:true,party_revision:party.revision});
          }
          if (ownChannel) Object.assign(data,{channel:channel.value,carrier:carrier.value});
        }
        await save("edit",data);
        if (remember.checked) await api.loadParties(true);
      },opener);
    }
    function matching(own,opener) {
      const period=control("对方开单月份",null,month.value,"month");
      const platform=control("平台",{"":"全部平台",yunda:"韵达",ronghui:"融辉",best:"百世"},"");
      const account=control("平台账号",{"":"全部账号"},"");
      const search=control("单号或收件信息",null,"","search");
      const confirm=toggle("已核实跨日发货");
      const view=el("div",null,"finance-stack fo-results");
      const ownSide=el("section",null,"fo-own");
      const choice=note("请从清单中手动选择一票。");
      ownSide.append(el("strong",own.own_no),note(evidence(own)),note(own.order_note||""),
        shortcut(own),choice,confirm.wrap);
      const compare=el("div",null,"fo-match");
      compare.append(ownSide,view);
      let candidates=[], selected=null, loading=false;
      const draw=()=>{
        view.replaceChildren();selected=null;confirm.checked=false;confirm.wrap.hidden=true;
        choice.textContent="请从清单中手动选择一票。";
        const key=search.value.trim();
        const found=candidates.filter(r=>(!platform.value || r.channel===platform.value)&&
          (!account.value || r.provider_account===account.value)&&(!key||
          [r.own_no,r.downstream,r.provider_account,r.customer,r.raw.receiver_name,r.raw.receiver_phone,r.raw.receiver_address,
            r.raw.destination_site,...(r.raw.parcels||[]).map(p=>p.number)].some(s=>String(s||"").includes(key))));
        if (!found.length) {view.append(note("没有符合条件的平台单。请核对范围，或先拉取寄件。"));return;}
        const line=table(view,["选择","账号与单号","寄件与收件信息"]);
        for (const row of found.slice(0,200)) {
          const radio=el("input");radio.type="radio";radio.name="match";
          radio.setAttribute("aria-label","匹配 "+row.provider_account+" "+row.own_no);
          radio.disabled=Boolean(row.assigned || row.issue || row.revenue!=null || row.cost!=null);
          radio.onchange=()=>{
            selected=row;choice.textContent="将绑定 "+channels[row.channel]+" · "+row.provider_account+" · "+row.own_no;
            confirm.checked=false;confirm.wrap.hidden=row.open_date===own.open_date;
          };
          line(radio,pair(row.own_no,channels[row.channel]+" · "+row.provider_account),
            pair(evidence(row),row.assigned?"已归属 "+row.assigned:row.issue || (radio.disabled?"请先退回已核实的金额":"")));
        }
        if(found.length>200) view.append(note("先显示 200 票，请按单号或收件资料缩小范围。"));
      };
      const load=async()=>{
        if (loading || !period.value) return;
        const chosen=period.value;
        selected=null;loading=true;view.replaceChildren(note("正在核对可用平台单…"));
        try {
          const rows=await get(base+"orders?month="+chosen);
          if (period.value!==chosen) return;
          candidates=rows.filter(isPlatform);
          for (const parent of rows.filter(x=>x.bound)) {
            const b=parent.bound;
            candidates.push({...b,origin:b.channel,raw:b.details,assigned:parent.own_no});
          }
          account.replaceChildren(new Option("全部账号",""));
          for (const value of new Set(candidates.map(x=>x.provider_account).filter(Boolean))) account.add(new Option(value,value));
          draw();
        } catch (err) {
          candidates=[];view.replaceChildren(note(err.message));
        } finally {loading=false;}
      };
      const content=modal(own.own_no+" · 匹配平台单",[bar(period.wrap,platform.wrap,account.wrap,search.wrap,action("查询",load)),
        note("请核对两边的账号、单号和收件资料。绑定后按自有单计一票，原平台单保留，运输成本需要重新复核。"),
        compare],"确认绑定",async()=>{
        if (loading || !selected) throw new Error("请手动选择平台单。");
        await save("bind",{...identity(own),other_id:selected.id,other_revision:selected.revision,confirm_date:confirm.checked});
      },opener);
      content.closest("dialog").classList.add("fo-wide");
      period.onchange=load;platform.onchange=account.onchange=search.oninput=draw;
      load();
    }
    function adjust(r,op) {
      const buttons={remove:"删除误录",return:"退回修改",exclude:"作废或排除",unbind:"解除绑定",acknowledge:"核对原站变更"};
      const reason=control("操作原因");reason.maxLength=255;
      const field=control("退回项目",{revenue:"仅收入",cost:"仅运输成本",dispatch:"整票退回待核对"},"revenue");
      const also=toggle("同时作废后台博益原单");
      const options=[note(evidence(r))];
      if (op==="return") options.push(field,note("仅退回指定项目。已结算、入账的金额请通过调价或差额处理。"));
      if (op==="exclude" || op==="remove") {
        options.push(note("排除后保留处理记录，不再统计。已有的绑定会解除，平台单独立保留、运费重新人工核实。"));
        if (op==="exclude" && r.origin==="boyi") options.push(also);
      }
      if (op==="unbind") options.push(note("解除后恢复平台单，清除自有单的运输成本及其费用选择。"));
      if (op==="acknowledge") options.push(note(r.source_alert),
        el("pre",JSON.stringify(r.bound?.details?._new_snapshot||r.raw._new_snapshot||"原站本次没有返回该票",null,2),"finance-raw-record"),
        note("此处可核实差异并保留当前业务。若发货已取消，请退出后执行作废。"));
      modal(r.own_no+" · "+buttons[op],[...options,reason],buttons[op],async()=>{
        if (!reason.value.trim()) throw new Error("请填写操作原因。");
        const data={...identity(r),reason:reason.value.trim()};
        if (op==="return") data.field=field.value;
        if (also.checked) {
          if (!await window.boyiAsk("确认同时作废后台博益单 "+r.own_no+" 并将其从财务排除？不会操作平台订单。")) return false;
          data.void_original=true;
        }
        const result=await save(op,data);
        if (op==="exclude") api.say(result.voided?"已作废博益原单并从财务排除。":"已从财务排除，原业务单保留。");
      });
    }
    function review(r,opener) {
      const prior=r.revenue??"";
      const income=amount("人工确认总运费",prior);
      income.disabled=Boolean(r.statement_id);
      const cost=amount("实际中转成本",r.cost??"");
      const basis=control("成本依据（零成本必填）",null,r.cost_basis);
      const reason=control("核定或调价依据");
      const posting=control("入账或差额日期",null,"","date");
      const now=toggle("保存后立即预览差额凭证");
      const zero=toggle("明确确认零成本"), platform=platforms.includes(r.channel);
      const mode=control("成本方式",{actual:"按实际流水核实",accrual:"先核定，扣款后补差"},"actual");
      const estimate=amount("核定运输成本",r.cost_mode==="accrual"?r.cost:"");
      const fields=[income], chosen=[];
      const detail=el("div",null,"finance-stack finance-charge-review");
      if (r.channel!=="pending") fields.push(...(platform?[mode,estimate,zero,basis]:[cost,basis]));
      if (r.posted.cost) mode.querySelector("option[value=accrual]").disabled=true;
      fields.push(reason,posting,detail);
      if (r.posted.revenue || r.posted.cost) fields.push(now);
      modal(r.own_no+" · 收支复核",fields,"确认所填项目",async()=>{
        const data={...identity(r),basis:basis.value,reason:reason.value,posting_date:posting.value};
        if (!income.disabled && income.value!=="" && (prior==="" || income.value!==String(prior))) data.revenue=income.value;
        if (r.channel==="line" && cost.value!=="" && (cost.value!==String(r.cost) || basis.value!==r.cost_basis))
          data.cost=cost.value;
        if (platform && mode.value==="accrual") {
          data.accrual=true;data.cost=estimate.value;
        } else if (platform && (zero.checked || chosen.some(v=>v.box.checked))) {
          data.selected=chosen.filter(v=>v.box.checked).map(v=>v.id);
          data.zero=zero.checked;data.charge_digest=r.current_digest;
        }
        const result=await save("confirm",data);
        corrections(result,now.checked);
      },opener);
      const suggestion=r.quoted_price??amountHint(r);
      detail.append(note(evidence(r)+" · "+channels[r.channel]+(r.downstream?" / "+r.downstream:"")),
        note((r.statement_id?"已结算，收入请从客户结算单更正。":suggestion!==""?"参考运费 "+num(suggestion)+" 元，请手工核实。":"客户运费未填可先核对发货。")+
          (r.raw.cost!=null?" 原填中转费 "+num(r.raw.cost)+" 元。":"")),
        note("月结收入需填写核定依据。已入账的变更须注明依据并指定差额日期。留空的金额保持原状。"));
      if (!platform) return;
      const chargePanel=el("div",null,"finance-stack");
      mode.onchange=()=>{
        const actual=mode.value==="actual";
        chargePanel.hidden=zero.wrap.hidden=!actual;estimate.wrap.hidden=actual;
      };
      mode.onchange();detail.append(chargePanel);
      const line=table(chargePanel,["计入","费用项目","实际流水","扣款日","流水号"]);
      for (const f of r.charges) {
        const box=check(f.label);box.checked=f.selected_order===r.id;
        box.disabled=Boolean(f.selected_order && f.selected_order!==r.id);
        chosen.push({id:f.id,box});line(box,f.label,num(f.amount),f.business_date,f.line_key);
      }
      if (!r.charges.length) chargePanel.append(note("未取得匹配的实际扣款。可先确认收入，或凭可靠依据核定运输成本。"));
      const total=note("");
      const recalc=()=>{
        const selected=r.charges.filter((_,i)=>chosen[i].box.checked);
        const sum=selected.reduce((n,x)=>n+(x.amount.startsWith("-")?1n:-1n)*api.units(x.amount.replace(/^-/,"")),0n);
        total.textContent=selected.length?"选中 "+selected.length+" 项 · 成本净额 "+ui.fmt(sum):"未选择扣款";
      };
      if (r.charges.length) chargePanel.append(bar(action("选择全部可用流水",()=>{
        for (const x of chosen) x.box.checked=!x.box.disabled;zero.checked=false;recalc();
      }),note("原站净额 "+num(r.platform_net)+" 元"+(r.cost_difference!=null?" · 与已核成本差 "+num(r.cost_difference)+" 元":""))));
      chargePanel.append(total);
      for (const x of chosen) x.box.onchange=recalc;
      recalc();
    }
    function dispatch(rows) {
      const pending=rows.filter(r=>r.dispatch_status==="pending");
      if (!pending.length) throw new Error("请选择待核对的开单，已确认的单据可直接补充缺项。");
      if (pending.length>500) throw new Error("一次最多核对 500 票，请分批操作。");
      const view=el("div",null,"finance-stack fo-results");
      const line=table(view,["单号与渠道","客户","结算方式","暂定价依据","已核现结 / 月结暂定","备注"]);
      const entries=pending.map(r=>{
        const mode=control("结算方式 "+r.own_no,terms,r.settlement_type);
        const basis=control("定价依据 "+r.own_no,methods,r.price_basis||"");
        const price=amount("客户运费 "+r.own_no,r.settlement_type==="monthly"?r.quoted_price:r.revenue);
        const sync=()=>{
          price.placeholder=mode.value==="monthly"?"暂定价":"留空待补";
          price.disabled=!accounting() && mode.value==="spot";
        };
        mode.onchange=()=>{price.value="";sync();};sync();
        line(pair(r.own_no,channels[r.channel]+" "+(r.downstream||"")),pair(r.customer,evidence(r)),
          mode,basis,price,pair(r.order_note||"—",amountHint(r)!==""?"原填 "+num(amountHint(r)):""));
        return {r,price,mode,basis};
      });
      const content=modal("一次确认发货 "+pending.length+" 票",[
        note("跳过已确认 "+(rows.length-pending.length)+" 票。运费和成本可后补。现结运费填入后视为人工核实，月结先保留暂定价。"),
        view],"确认发货",async()=>{
          const items=entries.map(({r,price,mode,basis})=>{
            const data={...identity(r),settlement_type:mode.value,price_basis:basis.value};
            if (price.value && !price.disabled) data[mode.value==="spot"?"revenue":"quoted_price"]=price.value;
            return data;
          });
          const result=await save("dispatch",{items});
          api.say("确认发货 "+result.count+" 票 · 待补收入 "+result.missing+" 票 · 月结待对账 "+result.monthly+" 票。");
        });
      content.closest("dialog").classList.add("fo-wide");
      view.onkeydown=e=>{
        if (e.key==="Enter" && !e.isComposing) {
          const next=entries.findIndex(v=>v.price===e.target);
          if (next<0) return;
          e.preventDefault();entries.slice(next+1).find(x=>!x.price.disabled)?.price.focus();
        }
      };
    }
    function accrue(rows) {
      if (rows.some(r=>!platforms.includes(r.channel) || r.dispatch_status!=="confirmed" || r.posted.cost || r.charge_digest))
        throw new Error("请仅选择已确认发货、未核对扣款、成本尚未入账的平台单。");
      const basis=control("运输成本依据");basis.maxLength=255;
      const view=el("div",null,"finance-stack fo-results");
      const line=table(view,["平台与账号","平台单号","核定成本"]);
      const entries=rows.map(r=>{
        const price=amount("核定成本 "+r.own_no,r.cost);
        line(channels[r.channel]+" · "+r.provider_account,r.downstream,price);
        return {r,price};
      });
      const total=note("");
      total.setAttribute("role","status");
      const recalculate=()=>{
        const values=entries.map(({price})=>api.units(price.value));
        const missing=values.filter(v=>v==null).length;
        total.textContent="已填 "+(values.length-missing)+" / "+values.length+" 票 · "+
          (missing?"合计待计算，请核实剩余 "+missing+" 票":"核定合计 "+ui.fmt(values.reduce((sum,v)=>sum+v,0n))+" 元");
      };
      view.oninput=recalculate;recalculate();
      modal("批量核定运输成本",[basis,note("须有可靠依据，实际扣款到齐后再对账补差。"),view,total],"核定",async()=>{
        await save("accrue",{basis:basis.value,items:entries.map(({r,price})=>({...identity(r),cost:price.value}))});
      });
    }
    async function mapCarrier(rows) {
      const provider=partySelect("成本往来单位",await api.loadParties());
      const remember=toggle("同一渠道和承运商下次沿用");
      const keys=[...new Set(rows.map(r=>channels[r.channel]+" · "+(r.channel==="line"?r.carrier:r.provider_account)))];
      modal("指定成本往来单位",[note(keys.join("、")),provider,remember],"保存",async()=>{
        await save("carrier",{items:rows.map(identity),party_id:provider.value,remember:remember.checked});
      });
    }
    function extraActions(r) {
      const ops=[];
      const editButton=action("修改与备注",()=>edit(r,editButton));
      const bind=action("匹配平台单",()=>matching(r,bind));
      if (api.canManage) {
        ops.push(editButton);
        if (r.dispatch_status==="pending") ops.push(action("确认发货",()=>dispatch([r])));
        if (!isPlatform(r) && !r.bound) ops.push(bind);
        if (r.origin==="paper" && r.dispatch_status==="pending") ops.push(action("删除误录",()=>adjust(r,"remove")));
      }
      if (accounting()) {
        if (r.bound || !isPlatform(r) && platforms.includes(r.channel)) ops.push(action("解除绑定",()=>adjust(r,"unbind")));
        if (r.source_alert) ops.push(action("核对原站变更",()=>adjust(r,"acknowledge")));
        if (r.dispatch_status==="confirmed") ops.push(
          action(r.statement_id?"更正结算价":"对账结算",()=>ui.settlements.settle([r])),
          action("退回修改",()=>adjust(r,"return")));
        ops.push(action("作废或排除",()=>adjust(r,"exclude")));
      }
      return ops;
    }
    function batch(toolbar,chosen) {
      if (!api.canManage) return;
      toolbar.append(action("确认发货",()=>dispatch(chosen()),true),action("批量扫描附件",()=>api.openScans({
        area:"order",targets:chosen().map(ticket),onFiled:refresh})));
      if (accounting()) toolbar.append(
        action("对账结算",()=>ui.settlements.settle(chosen())),
        action("批量制证",()=>ui.postings.orders(chosen())),
        action("核定成本",()=>accrue(chosen())),
        action("指定承运往来",()=>mapCarrier(chosen())));
    }
    return {review,edit,extraActions,batch,shortcut,amountHint,matching,sources,terms};
  };
})();
