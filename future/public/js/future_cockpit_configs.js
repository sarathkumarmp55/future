// Future cockpit dashboards: what each dashboard shows (see future_cockpit.js for the engine).
// Each entry returns its CONFIG: data sources (doctype, fields, filters), KPI tiles, trend, donut,
// bars and list. refresh = seconds between automatic updates (default 120).
window.FutureCockpit = window.FutureCockpit || {};
FutureCockpit.configs = FutureCockpit.configs || {};

FutureCockpit.configs.executive = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const WON=['Payment Done','Converted Student'];
const CONFIG=({title:'EDFUTURE · EXECUTIVE COCKPIT',subtitle:'The whole institute at a glance — fees, collections, leads and people',refresh:300,
data:{si:{dt:'Sales Invoice',fields:['name','customer','customer_name','status','base_net_total','outstanding_amount','posting_date','due_date'],filters:[['docstatus','=',1],['is_return','=',0]]},
pi:{dt:'Purchase Invoice',fields:['name','supplier','base_net_total','outstanding_amount','posting_date'],filters:[['docstatus','=',1]]},
pe:{dt:'Payment Entry',fields:['name','payment_type','mode_of_payment','base_received_amount','base_paid_amount','posting_date'],filters:[['docstatus','=',1],['posting_date','>=',Y12]]},
ld:{dt:'Lead',fields:['name','status','creation'],filters:[]},
emp:{dt:'Employee',fields:['name','status'],filters:[['status','=','Active']]}},
kpis:[{label:'Billed this year',icon:'cash',ds:'si',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=YS),'base_net_total'),spark:{date:'posting_date',val:'base_net_total'},route:['Sales Invoice',{docstatus:1}]},
{label:'Collected (12m)',icon:'bolt',color:'#15803d',ds:'pe',fmt:'money',value:r=>S(r.filter(x=>x.payment_type==='Receive'),'base_received_amount'),spark:{date:'posting_date',val:x=>x.payment_type==='Receive'?x.base_received_amount:0},route:['Payment Entry',{payment_type:'Receive'}]},
{label:'Fees outstanding',icon:'alert',color:'#c2410c',ds:'si',fmt:'money',value:r=>S(r,'outstanding_amount'),note:r=>r.filter(x=>x.status==='Overdue').length+' overdue invoices',route:['Sales Invoice',{status:'Overdue'}]},
{label:'Payables',icon:'doc',color:'#d97706',ds:'pi',fmt:'money',value:r=>S(r,'outstanding_amount'),note:r=>r.filter(x=>x.outstanding_amount>0).length+' bills unpaid',route:['Purchase Invoice',{docstatus:1}]},
{label:'New leads this month',icon:'users',color:'#2563eb',ds:'ld',fmt:'num',value:r=>r.filter(x=>x.creation>=MS).length,spark:{date:'creation'},note:r=>r.filter(x=>x.creation>=M1&&x.creation<MS).length.toLocaleString()+' last month',route:['Lead',{}]},
{label:'Admissions from leads',icon:'check',color:'#be185d',ds:'ld',fmt:'num',value:r=>r.filter(x=>WON.includes(x.status)).length,note:()=>'payment done / converted',route:['Lead',{status:['in',WON]}]},
{label:'Active employees',icon:'users',color:'#0f766e',ds:'emp',fmt:'num',value:r=>r.length,note:()=>'headcount today',route:['Employee',{status:'Active'}]}],
trend:{title:'Billed vs collected vs purchases · 12 months',fmt:'money',series:[{name:'Billed',ds:'si',date:'posting_date',val:'base_net_total',color:'#9b111e'},{name:'Collected',ds:'pe',date:'posting_date',val:x=>x.payment_type==='Receive'?x.base_received_amount:0,color:'#15803d'},{name:'Purchases',ds:'pi',date:'posting_date',val:'base_net_total',color:'#d97706'}]},
donut:{title:'Lead funnel',ds:'ld',by:'status',center:'leads',route:['Lead'],colors:{Lead:'#94a3b8','Did Not Pick':'#d97706','Follow-up':'#2563eb','Set Reminder':'#7c3aed','Schedule Callback':'#0f766e',Qualified:'#be185d',Opportunity:'#a16207','Payment Done':'#15803d','Converted Student':'#166534',Disqualified:'#9b111e',Invalid:'#475569',Reassign:'#64748b','Close Lead':'#334155'}},
bars:{title:'Collections by mode of payment · 12 months',ds:'pe',by:'mode_of_payment',val:'base_received_amount',fmt:'money',filter:x=>x.payment_type==='Receive',top:7,route:['Payment Entry',{payment_type:'Receive'}]},
list:{title:'Needs attention · largest overdue fees',ds:'si',filter:x=>x.status==='Overdue'&&x.outstanding_amount>0,sort:(a,b)=>b.outstanding_amount-a.outstanding_amount,top:6,l1:x=>x.customer_name||x.customer,l2:x=>x.name+' · due '+frappe.datetime.str_to_user(x.due_date),v:x=>FutureCockpit.money(x.outstanding_amount),pill:x=>DD(TD,x.due_date)+' days late'}});
return CONFIG;
};

FutureCockpit.configs.sales = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=({title:'SALES COMMAND CENTER',subtitle:'Quotations, orders, invoicing and collections — live',
data:{q:{dt:'Quotation',fields:['name','party_name','customer_name','status','base_grand_total','transaction_date','valid_till'],filters:[['docstatus','<',2],['transaction_date','>=',frappe.datetime.add_months(MS,-23)]]},
so:{dt:'Sales Order',fields:['name','customer','status','base_grand_total','transaction_date','per_billed'],filters:[['docstatus','=',1]]},
si:{dt:'Sales Invoice',fields:['name','customer','status','base_net_total','base_grand_total','outstanding_amount','posting_date','due_date'],filters:[['docstatus','=',1],['is_return','=',0]]}},
kpis:[{label:'Invoiced this year',icon:'cash',ds:'si',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=YS),'base_net_total'),spark:{date:'posting_date',val:'base_net_total'},route:['Sales Invoice',{docstatus:1}]},
{label:'Invoiced last month',icon:'chart',ds:'si',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=M1&&x.posting_date<MS),'base_net_total'),spark:{date:'posting_date',val:'base_net_total'},route:['Sales Invoice',{docstatus:1}]},
{label:'Open quotations',icon:'doc',ds:'q',fmt:'money',value:r=>S(r.filter(x=>x.status==='Open'),'base_grand_total'),note:r=>r.filter(x=>x.status==='Open').length+' quotations open',route:['Quotation',{status:'Open'}]},
{label:'Order book',icon:'box',ds:'so',fmt:'money',value:r=>S(r.filter(x=>x.transaction_date>=YS),'base_grand_total'),spark:{date:'transaction_date',val:'base_grand_total'},route:['Sales Order',{docstatus:1}]},
{label:'Receivables due',icon:'alert',color:'#c2410c',ds:'si',fmt:'money',value:r=>S(r,'outstanding_amount'),note:r=>r.filter(x=>x.status==='Overdue').length+' invoices overdue',route:['Sales Invoice',{status:'Overdue'}]},
{label:'Quote win rate',icon:'target',color:'#15803d',ds:'q',fmt:'pct',value:r=>{const o=r.filter(x=>x.status==='Ordered').length,l=r.filter(x=>['Lost','Expired','Ordered'].includes(x.status)).length;return l?o/l*100:0;},note:r=>'ordered vs closed (24 months)',route:['Quotation',{status:'Ordered'}]}],
trend:{title:'Invoiced vs quoted · last 12 months',fmt:'money',series:[{name:'Invoiced',ds:'si',date:'posting_date',val:'base_net_total',color:'#9b111e'},{name:'Quoted',ds:'q',date:'transaction_date',val:'base_grand_total',color:'#475569'}],route:['Sales Invoice',{docstatus:1}]},
donut:{title:'Quotation pipeline',ds:'q',by:'status',center:'quotes',route:['Quotation'],colors:{Open:'#9b111e',Ordered:'#15803d',Expired:'#d97706',Lost:'#c2410c',Draft:'#94a3b8',Cancelled:'#475569'}},
bars:{title:'Top customers · invoiced this year',ds:'si',by:'customer',val:'base_net_total',fmt:'money',filter:x=>x.posting_date>=YS,top:8,route:['Sales Invoice',{docstatus:1}]},
list:{title:'Overdue invoices · biggest first',ds:'si',filter:x=>x.status==='Overdue'&&x.outstanding_amount>0,sort:(a,b)=>b.outstanding_amount-a.outstanding_amount,top:6,l1:x=>x.customer,l2:x=>x.name+' · due '+frappe.datetime.str_to_user(x.due_date),v:x=>FutureCockpit.money(x.outstanding_amount),pill:x=>DD(TD,x.due_date)+' days late'}});
return CONFIG;
};

FutureCockpit.configs.crm = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const WON=['Payment Done','Converted Student'],FOLLOW=['Follow-up','Set Reminder','Schedule Callback','Did Not Pick'],CLOSED=['Disqualified','Invalid','Close Lead'].concat(WON);
const CONFIG=({title:'CRM · LEAD INTELLIGENCE',subtitle:'Lead flow, sources and admissions for the sales team',refresh:300,
data:{ld:{dt:'Lead',fields:['name','lead_name','status','utm_source','lead_owner','creation'],filters:[]},op:{dt:'Opportunity',fields:['name','party_name','customer_name','status','opportunity_amount','transaction_date'],filters:[]}},
kpis:[{label:'Total leads',icon:'users',ds:'ld',fmt:'num',value:r=>r.length,note:r=>r.filter(x=>!CLOSED.includes(x.status)).length.toLocaleString()+' still in play',route:['Lead',{}]},
{label:'New this month',icon:'bolt',color:'#2563eb',ds:'ld',fmt:'num',value:r=>r.filter(x=>x.creation>=MS).length,spark:{date:'creation'},route:['Lead',{}]},
{label:'Not worked yet',icon:'clock',color:'#475569',ds:'ld',fmt:'num',value:r=>r.filter(x=>x.status==='Lead').length,note:()=>'status still Lead',route:['Lead',{status:'Lead'}]},
{label:'In follow-up',icon:'cal',color:'#d97706',ds:'ld',fmt:'num',value:r=>r.filter(x=>FOLLOW.includes(x.status)).length,note:()=>'follow-up, reminder, callback, not picked',route:['Lead',{status:['in',FOLLOW]}]},
{label:'Qualified',icon:'target',color:'#be185d',ds:'ld',fmt:'num',value:r=>r.filter(x=>['Qualified','Opportunity'].includes(x.status)).length,note:()=>'qualified + opportunity',route:['Lead',{status:['in',['Qualified','Opportunity']]}]},
{label:'Admissions',icon:'check',color:'#15803d',ds:'ld',fmt:'num',value:r=>r.filter(x=>WON.includes(x.status)).length,note:r=>(r.length?(r.filter(x=>WON.includes(x.status)).length/r.length*100).toFixed(1):'0')+'% of leads',route:['Lead',{status:['in',WON]}]},
{label:'Open opportunities',icon:'chart',color:'#a16207',ds:'op',fmt:'num',value:r=>r.filter(x=>x.status==='Open').length,note:r=>FutureCockpit.money(S(r.filter(x=>x.status==='Open'),'opportunity_amount')),route:['Opportunity',{status:'Open'}]}],
trend:{title:'Leads created per month · 12 months',fmt:'num',series:[{name:'New leads',ds:'ld',date:'creation',color:'#9b111e'},{name:'Now admitted',ds:'ld',date:'creation',val:x=>WON.includes(x.status)?1:0,color:'#15803d'}],route:['Lead',{}]},
donut:{title:'Lead status',ds:'ld',by:'status',center:'leads',route:['Lead'],colors:{Lead:'#94a3b8','Did Not Pick':'#d97706','Follow-up':'#2563eb','Set Reminder':'#7c3aed','Schedule Callback':'#0f766e',Qualified:'#be185d',Opportunity:'#a16207','Payment Done':'#15803d','Converted Student':'#166534',Disqualified:'#9b111e',Invalid:'#475569',Reassign:'#64748b','Close Lead':'#334155'}},
bars:{title:'Lead sources',ds:'ld',by:'utm_source',top:8,fmt:'num',route:['Lead']},
list:{title:'Latest leads',ds:'ld',top:7,l1:x=>x.lead_name||x.name,l2:x=>(x.utm_source||'no source')+' · '+frappe.datetime.prettyDate(x.creation),v:x=>x.status}});
return CONFIG;
};

FutureCockpit.configs.finance = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=({title:'FINANCE COMMAND CENTER',subtitle:'Revenue, spend, receivables ageing, payables and GST',
data:{si:{dt:'Sales Invoice',fields:['name','customer','status','base_net_total','base_total_taxes_and_charges','outstanding_amount','posting_date','due_date'],filters:[['docstatus','=',1]]},pi:{dt:'Purchase Invoice',fields:['name','supplier','base_net_total','base_total_taxes_and_charges','outstanding_amount','posting_date','due_date'],filters:[['docstatus','=',1]]},je:{dt:'Journal Entry',fields:['name','voucher_type','total_debit','posting_date','title'],filters:[['docstatus','=',1],['posting_date','>=',Y12]]}},
kpis:[{label:'Revenue this year',icon:'cash',ds:'si',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=YS),'base_net_total'),spark:{date:'posting_date',val:'base_net_total'},route:['Sales Invoice',{docstatus:1}]},
{label:'Spend this year',icon:'doc',color:'#d97706',ds:'pi',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=YS),'base_net_total'),spark:{date:'posting_date',val:'base_net_total'},route:['Purchase Invoice',{docstatus:1}]},
{label:'Receivables',icon:'alert',color:'#c2410c',ds:'si',fmt:'money',value:r=>S(r,'outstanding_amount'),note:r=>FutureCockpit.money(S(r.filter(x=>x.due_date<frappe.datetime.add_days(TD,-90)),'outstanding_amount'))+' over 90 days',route:['Sales Invoice',{status:'Overdue'}]},
{label:'Payables',icon:'clock',color:'#475569',ds:'pi',fmt:'money',value:r=>S(r,'outstanding_amount'),route:['Purchase Invoice',{docstatus:1}]},
{label:'Output GST this year',icon:'shield',color:'#15803d',ds:'si',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=YS),'base_total_taxes_and_charges'),route:['Sales Invoice',{docstatus:1}]},
{label:'Input GST this year',icon:'shield',color:'#2563eb',ds:'pi',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=YS),'base_total_taxes_and_charges'),route:['Purchase Invoice',{docstatus:1}]},
{label:'Journal entries (12m)',icon:'chart',color:'#7c3aed',ds:'je',fmt:'num',value:r=>r.length,spark:{date:'posting_date'},route:['Journal Entry',{docstatus:1}]}],
trend:{title:'Revenue vs spend · 12 months',fmt:'money',series:[{name:'Revenue',ds:'si',date:'posting_date',val:'base_net_total',color:'#9b111e'},{name:'Spend',ds:'pi',date:'posting_date',val:'base_net_total',color:'#d97706'}]},
donut:{title:'Receivables ageing',ds:'si',filter:x=>x.outstanding_amount>0,by:x=>{const d=DD(TD,x.due_date);return d<=0?'Not due':d<=30?'1-30 days':d<=60?'31-60 days':d<=90?'61-90 days':'90+ days';},val:'outstanding_amount',fmt:'money',center:'outstanding',order:['Not due','1-30 days','31-60 days','61-90 days','90+ days'],colors:{'Not due':'#15803d','1-30 days':'#9b111e','31-60 days':'#d97706','61-90 days':'#be185d','90+ days':'#c2410c'},route:['Sales Invoice',{docstatus:1}]},
bars:{title:'Receivables by customer',ds:'si',by:'customer',val:'outstanding_amount',fmt:'money',filter:x=>x.outstanding_amount>0,top:8,route:['Sales Invoice',{docstatus:1}]},
list:{title:'Latest journal entries',ds:'je',top:6,l1:x=>x.title||x.name,l2:x=>x.voucher_type+' · '+frappe.datetime.str_to_user(x.posting_date),v:x=>FutureCockpit.money(x.total_debit)}});
return CONFIG;
};

FutureCockpit.configs.cash = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=({title:'CASH & PAYMENTS',subtitle:'Money in, money out and payment channels',
data:{pe:{dt:'Payment Entry',fields:['name','party','payment_type','mode_of_payment','base_received_amount','base_paid_amount','posting_date'],filters:[['docstatus','=',1]]}},
kpis:[{label:'Received (12m)',icon:'bolt',color:'#15803d',ds:'pe',fmt:'money',value:r=>S(r.filter(x=>x.payment_type==='Receive'&&x.posting_date>=Y12),'base_received_amount'),spark:{date:'posting_date',val:x=>x.payment_type==='Receive'?x.base_received_amount:0},route:['Payment Entry',{payment_type:'Receive'}]},
{label:'Paid out (12m)',icon:'cash',color:'#c2410c',ds:'pe',fmt:'money',value:r=>S(r.filter(x=>x.payment_type==='Pay'&&x.posting_date>=Y12),'base_paid_amount'),spark:{date:'posting_date',val:x=>x.payment_type==='Pay'?x.base_paid_amount:0},route:['Payment Entry',{payment_type:'Pay'}]},
{label:'Net cash flow (12m)',icon:'chart',ds:'pe',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=Y12),x=>x.payment_type==='Receive'?x.base_received_amount:x.payment_type==='Pay'?-x.base_paid_amount:0),route:['Payment Entry',{}]},
{label:'Payments recorded',icon:'doc',color:'#475569',ds:'pe',fmt:'num',value:r=>r.length,route:['Payment Entry',{docstatus:1}]}],
trend:{title:'Cash in vs cash out · 12 months',fmt:'money',series:[{name:'In',ds:'pe',date:'posting_date',val:x=>x.payment_type==='Receive'?x.base_received_amount:0,color:'#15803d',type:'bar'},{name:'Out',ds:'pe',date:'posting_date',val:x=>x.payment_type==='Pay'?x.base_paid_amount:0,color:'#c2410c',type:'bar'}]},
donut:{title:'By payment mode',ds:'pe',by:'mode_of_payment',val:x=>x.base_received_amount||x.base_paid_amount,fmt:'money',center:'total',route:['Payment Entry']},
bars:{title:'Top parties by amount',ds:'pe',by:'party',val:x=>x.base_received_amount||x.base_paid_amount,fmt:'money',top:8,route:['Payment Entry']},
list:{title:'Latest payments',ds:'pe',top:7,l1:x=>x.party||x.name,l2:x=>x.payment_type+' · '+(x.mode_of_payment||'')+' · '+frappe.datetime.str_to_user(x.posting_date),v:x=>(x.payment_type==='Receive'?'+ ':'− ')+FutureCockpit.money(x.base_received_amount||x.base_paid_amount)}});
return CONFIG;
};

FutureCockpit.configs.expense = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=({title:'EXPENSES & ADVANCES',subtitle:'Employee claims, approvals and advances',
data:{ec:{dt:'Expense Claim',fields:['name','employee_name','status','total_claimed_amount','total_sanctioned_amount','posting_date','department','docstatus'],filters:[['docstatus','<',2]]},ea:{dt:'Employee Advance',fields:['name','employee_name','status','advance_amount','paid_amount','claimed_amount','posting_date','docstatus'],filters:[['docstatus','<',2]]}},
kpis:[{label:'Claimed this year',icon:'cash',ds:'ec',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=YS),'total_claimed_amount'),spark:{date:'posting_date',val:'total_claimed_amount'},route:['Expense Claim',{}]},
{label:'Draft / to approve',icon:'clock',color:'#d97706',ds:'ec',fmt:'num',value:r=>r.filter(x=>x.docstatus===0).length,note:r=>FutureCockpit.money(S(r.filter(x=>x.docstatus===0),'total_claimed_amount')),route:['Expense Claim',{docstatus:0}]},
{label:'Unpaid claims',icon:'alert',color:'#c2410c',ds:'ec',fmt:'num',value:r=>r.filter(x=>x.status==='Unpaid').length,note:r=>FutureCockpit.money(S(r.filter(x=>x.status==='Unpaid'),'total_sanctioned_amount')),route:['Expense Claim',{status:'Unpaid'}]},
{label:'Advances outstanding',icon:'bolt',color:'#475569',ds:'ea',fmt:'money',value:r=>S(r.filter(x=>x.docstatus===1),x=>(x.paid_amount||0)-(x.claimed_amount||0)),route:['Employee Advance',{}]},
{label:'Avg claim',icon:'chart',color:'#15803d',ds:'ec',fmt:'money',value:r=>r.length?S(r,'total_claimed_amount')/r.length:0,route:['Expense Claim',{}]}],
trend:{title:'Claims vs advances · 12 months',fmt:'money',series:[{name:'Claims',ds:'ec',date:'posting_date',val:'total_claimed_amount',color:'#9b111e'},{name:'Advances',ds:'ea',date:'posting_date',val:'advance_amount',color:'#475569'}]},
donut:{title:'Claim status',ds:'ec',by:'status',center:'claims',route:['Expense Claim'],colors:{Paid:'#15803d',Unpaid:'#c2410c',Draft:'#94a3b8',Rejected:'#475569',Submitted:'#9b111e'}},
bars:{title:'Top claimants · this year',ds:'ec',filter:x=>x.posting_date>=YS,by:'employee_name',val:'total_claimed_amount',fmt:'money',top:8,route:['Expense Claim']},
list:{title:'Latest claims',ds:'ec',sort:(a,b)=>(b.posting_date||'').localeCompare(a.posting_date||''),top:7,l1:x=>x.employee_name,l2:x=>x.name+' · '+frappe.datetime.str_to_user(x.posting_date),v:x=>FutureCockpit.money(x.total_claimed_amount),pill:x=>x.status==='Unpaid'?'unpaid':x.docstatus===0?'draft':''}});
return CONFIG;
};

FutureCockpit.configs.people = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=({title:'PEOPLE & LIFECYCLE',subtitle:'Headcount, joiners, leavers, birthdays and work anniversaries',
data:{emp:{dt:'Employee',fields:['name','employee_name','status','department','designation','gender','date_of_joining','date_of_birth','relieving_date','employment_type'],filters:[]}},
kpis:[{label:'Active employees',icon:'users',ds:'emp',fmt:'num',value:r=>r.filter(x=>x.status==='Active').length,route:['Employee',{status:'Active'}]},
{label:'Joined this year',icon:'bolt',color:'#15803d',ds:'emp',fmt:'num',value:r=>r.filter(x=>x.date_of_joining>=YS).length,route:['Employee',{}]},
{label:'Left this year',icon:'alert',color:'#c2410c',ds:'emp',fmt:'num',value:r=>r.filter(x=>x.relieving_date&&x.relieving_date>=YS).length,route:['Employee',{status:'Left'}]},
{label:'Avg tenure',icon:'clock',color:'#475569',ds:'emp',fmt:'num',value:r=>{const a=r.filter(x=>x.status==='Active'&&x.date_of_joining);return a.length?a.reduce((s,x)=>s+DD(TD,x.date_of_joining),0)/a.length/365:0;},note:()=>'years (active staff)',route:['Employee',{status:'Active'}]},
{label:'Birthdays this month',icon:'cal',color:'#be185d',ds:'emp',fmt:'num',value:r=>r.filter(x=>x.status==='Active'&&(x.date_of_birth||'').slice(5,7)===TD.slice(5,7)).length,route:['Employee',{status:'Active'}]}],
donut:{title:'Active by gender',ds:'emp',filter:x=>x.status==='Active',by:'gender',center:'people',route:['Employee',{status:'Active'}]},
trend:{title:'Joiners per month',fmt:'num',months:24,series:[{name:'Joined',ds:'emp',date:'date_of_joining',color:'#15803d',type:'bar'},{name:'Left',ds:'emp',date:'relieving_date',color:'#c2410c',type:'bar'}]},
bars:{title:'Active by designation',ds:'emp',filter:x=>x.status==='Active',by:'designation',top:8,fmt:'num',route:['Employee',{status:'Active'}]},
list:{title:'Celebrations this month 🎉',ds:'emp',filter:x=>x.status==='Active'&&(((x.date_of_birth||'').slice(5,7)===TD.slice(5,7))||((x.date_of_joining||'').slice(5,7)===TD.slice(5,7)&&x.date_of_joining<YS)),sort:(a,b)=>(a.date_of_birth||'').slice(8).localeCompare((b.date_of_birth||'').slice(8)),top:7,empty:'No birthdays or anniversaries this month',l1:x=>x.employee_name,l2:x=>(x.designation||''),v:x=>((x.date_of_birth||'').slice(5,7)===TD.slice(5,7)?'🎂 '+(x.date_of_birth||'').slice(8)+' '+mlabel(TD.slice(0,7)).split(' ')[0]:'🏅 '+(+TD.slice(0,4)-(+x.date_of_joining.slice(0,4)))+' yrs')}});
return CONFIG;
};

FutureCockpit.configs.attendance = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=((function(){const firstIn=rows=>{const m={};rows.forEach(x=>{const k=x.employee_name+'|'+String(x.time).slice(0,10);if(!m[k]||x.time<m[k].time)m[k]=x;});return Object.values(m);};const uniq=()=>{const s=new Set();return x=>{const k=x.employee_name+'|'+String(x.time).slice(0,10);if(s.has(k))return 0;s.add(k);return 1;};};
return {title:'ATTENDANCE · LIVE FLOOR',subtitle:'Who is in today, arrival times and attendance trend (from biometric check-ins)',
data:{emp:{dt:'Employee',fields:['name','employee_name','department','designation','status'],filters:[['status','=','Active']]},ci:{dt:'Employee Checkin',fields:['name','employee_name','log_type','time'],filters:[['time','>=',Y12]]},la:{dt:'Leave Application',fields:['name','employee_name','from_date','to_date','docstatus'],filters:[['docstatus','=',1],['to_date','>=',TD]]}},
kpis:[{label:'Active employees',icon:'users',ds:'emp',fmt:'num',value:r=>r.length,route:['Employee',{status:'Active'}]},
{label:'In today',icon:'check',color:'#15803d',ds:'ci',fmt:'num',value:r=>new Set(r.filter(x=>x.time>=TD).map(x=>x.employee_name)).size,note:r=>r.filter(x=>x.time>=TD).length+' punches today',route:['Employee Checkin',{}]},
{label:'Arrived after 9:15',icon:'clock',color:'#d97706',ds:'ci',fmt:'num',value:r=>firstIn(r.filter(x=>x.time>=TD)).filter(x=>String(x.time).slice(11,16)>'09:15').length,note:()=>'late arrivals today',route:['Employee Checkin',{}]},
{label:'On leave today',icon:'cal',color:'#475569',ds:'la',fmt:'num',value:r=>r.filter(x=>x.from_date<=TD&&x.to_date>=TD).length,route:['Leave Application',{docstatus:1}]},
{label:'Avg daily presence (30d)',icon:'target',color:'#9b111e',ds:'ci',fmt:'num',value:r=>{const f=firstIn(r.filter(x=>x.time>=frappe.datetime.add_days(TD,-30)));const days=new Set(f.map(x=>String(x.time).slice(0,10))).size;return days?f.length/days:0;},note:()=>'people per working day',route:['Employee Checkin',{}]}],
trend:{title:'Present employee-days per month',fmt:'num',series:[{name:'Present days',ds:'ci',date:'time',val:uniq(),color:'#15803d',type:'bar'}],route:['Employee Checkin',{}]},
donut:{title:'Arrival time · last 30 days',ds:'ci',filter:(()=>{const s=new Set();return x=>{if(x.time<frappe.datetime.add_days(TD,-30))return false;const k=x.employee_name+'|'+String(x.time).slice(0,10);if(s.has(k))return false;s.add(k);return true;};})(),by:x=>{const t=String(x.time).slice(11,16);return t<'08:00'?'Before 8:00':t<='09:00'?'8:00 – 9:00':t<='09:15'?'9:00 – 9:15':t<='10:00'?'9:15 – 10:00':'After 10:00';},order:['Before 8:00','8:00 – 9:00','9:00 – 9:15','9:15 – 10:00','After 10:00'],colors:{'Before 8:00':'#9b111e','8:00 – 9:00':'#15803d','9:00 – 9:15':'#475569','9:15 – 10:00':'#d97706','After 10:00':'#c2410c'},center:'arrivals'},
bars:{title:'Headcount by department',ds:'emp',by:x=>(x.department||'Not set').replace(/ - [A-Z0-9]+$/,''),top:8,fmt:'num',keepNotSet:true,route:b=>frappe.set_route('List','Employee')},
list:{title:'Latest check-ins',ds:'ci',sort:(a,b)=>String(b.time).localeCompare(String(a.time)),top:7,l1:x=>x.employee_name,l2:x=>frappe.datetime.str_to_user(x.time),v:x=>x.log_type||'—',dt:'Employee Checkin'}};})());
return CONFIG;
};

FutureCockpit.configs.leave = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=({title:'LEAVE CENTRE',subtitle:'Leave applications, days taken and who is away',
data:{la:{dt:'Leave Application',fields:['name','employee_name','leave_type','from_date','to_date','total_leave_days','docstatus'],filters:[['docstatus','<',2]]}},
kpis:[{label:'Applications this year',icon:'doc',ds:'la',fmt:'num',value:r=>r.filter(x=>x.from_date>=YS).length,spark:{date:'from_date'},route:['Leave Application',{}]},
{label:'Days taken this year',icon:'cal',color:'#d97706',ds:'la',fmt:'days',value:r=>S(r.filter(x=>x.from_date>=YS&&x.docstatus===1),'total_leave_days'),route:['Leave Application',{docstatus:1}]},
{label:'Awaiting approval',icon:'clock',color:'#c2410c',ds:'la',fmt:'num',value:r=>r.filter(x=>x.docstatus===0).length,route:['Leave Application',{docstatus:0}]},
{label:'Away today',icon:'users',color:'#475569',ds:'la',fmt:'num',value:r=>r.filter(x=>x.from_date<=TD&&x.to_date>=TD&&x.docstatus===1).length,route:['Leave Application',{docstatus:1}]},
{label:'Upcoming (30 days)',icon:'bolt',color:'#9b111e',ds:'la',fmt:'num',value:r=>r.filter(x=>x.from_date>TD&&x.from_date<=frappe.datetime.add_days(TD,30)).length,route:['Leave Application',{}]}],
trend:{title:'Leave days per month',fmt:'days',series:[{name:'Days',ds:'la',date:'from_date',val:'total_leave_days',color:'#d97706',type:'bar'}]},
donut:{title:'By leave type (this year)',ds:'la',filter:x=>x.from_date>=YS,by:'leave_type',val:'total_leave_days',fmt:'days',center:'days',route:['Leave Application']},
bars:{title:'Most leave days · this year',ds:'la',filter:x=>x.from_date>=YS,by:'employee_name',val:'total_leave_days',fmt:'days',top:8,route:['Leave Application']},
list:{title:'Recent & upcoming leave',ds:'la',sort:(a,b)=>b.from_date.localeCompare(a.from_date),top:7,l1:x=>x.employee_name,l2:x=>x.leave_type+' · '+frappe.datetime.str_to_user(x.from_date)+(x.to_date!==x.from_date?' → '+frappe.datetime.str_to_user(x.to_date):''),v:x=>x.total_leave_days+' d',pill:x=>x.docstatus===0?'pending':''}});
return CONFIG;
};

FutureCockpit.configs.payroll = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=({title:'PAYROLL',subtitle:'Payroll cost and salary slips — visible only to payroll users',
data:{ss:{dt:'Salary Slip',fields:['name','employee_name','department','net_pay','gross_pay','total_deduction','start_date','docstatus'],filters:[['docstatus','=',1]]},pe:{dt:'Payroll Entry',fields:['name','posting_date','status','start_date','end_date'],filters:[['docstatus','<',2]]}},
kpis:[{label:'Last month net pay',icon:'cash',ds:'ss',fmt:'money',value:r=>{const m=r.reduce((a,x)=>x.start_date>a?x.start_date:a,'').slice(0,7);return S(r.filter(x=>(x.start_date||'').startsWith(m)),'net_pay');},note:r=>{const m=r.reduce((a,x)=>x.start_date>a?x.start_date:a,'');return m?'payroll of '+mlabel(m.slice(0,7))+' '+m.slice(0,4):'';},route:['Salary Slip',{docstatus:1}]},
{label:'Gross pay this year',icon:'chart',color:'#475569',ds:'ss',fmt:'money',value:r=>S(r.filter(x=>x.start_date>=YS),'gross_pay'),spark:{date:'start_date',val:'gross_pay'},route:['Salary Slip',{docstatus:1}]},
{label:'Deductions this year',icon:'alert',color:'#c2410c',ds:'ss',fmt:'money',value:r=>S(r.filter(x=>x.start_date>=YS),'total_deduction'),route:['Salary Slip',{docstatus:1}]},
{label:'Slips this year',icon:'doc',color:'#15803d',ds:'ss',fmt:'num',value:r=>r.filter(x=>x.start_date>=YS).length,route:['Salary Slip',{docstatus:1}]},
{label:'Payroll runs',icon:'bolt',color:'#d97706',ds:'pe',fmt:'num',value:r=>r.length,route:['Payroll Entry',{}]}],
trend:{title:'Payroll cost per month',fmt:'money',series:[{name:'Gross',ds:'ss',date:'start_date',val:'gross_pay',color:'#475569',type:'bar'},{name:'Net',ds:'ss',date:'start_date',val:'net_pay',color:'#9b111e',type:'bar'}]},
donut:{title:'Payroll by department (this year)',ds:'ss',filter:x=>x.start_date>=YS,by:x=>(x.department||'Not set').replace(/ - [A-Z0-9]+$/,''),val:'net_pay',fmt:'money',center:'net pay'},
bars:{title:'Net pay by employee · last month',ds:'ss',filter:x=>x.start_date>=M1&&x.start_date<MS,by:'employee_name',val:'net_pay',fmt:'money',top:10,route:['Salary Slip']},
list:{title:'Latest payroll runs',ds:'pe',top:6,l1:x=>x.name,l2:x=>(x.start_date?frappe.datetime.str_to_user(x.start_date)+' → '+frappe.datetime.str_to_user(x.end_date):''),v:x=>x.status||''}});
return CONFIG;
};

FutureCockpit.configs.performance = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=({title:'PERFORMANCE',subtitle:'Appraisals, goals and feedback',
data:{ap:{dt:'Appraisal',fields:['name','employee_name','appraisal_cycle','final_score','docstatus','creation'],filters:[]},gl:{dt:'Goal',fields:['name','employee_name','progress','status','goal_name'],filters:[]},fb:{dt:'Employee Performance Feedback',fields:['name','total_score','creation'],filters:[]}},
kpis:[{label:'Appraisals',icon:'doc',ds:'ap',fmt:'num',value:r=>r.length,route:['Appraisal',{}]},
{label:'Avg final score',icon:'target',color:'#15803d',ds:'ap',fmt:'num',value:r=>{const a=r.filter(x=>x.final_score);return a.length?S(a,'final_score')/a.length:0;},route:['Appraisal',{}]},
{label:'Goals',icon:'check',color:'#475569',ds:'gl',fmt:'num',value:r=>r.length,note:r=>r.filter(x=>x.status==='Completed').length+' completed',route:['Goal',{}]},
{label:'Avg goal progress',icon:'chart',color:'#d97706',ds:'gl',fmt:'pct',value:r=>r.length?S(r,'progress')/r.length:0,route:['Goal',{}]},
{label:'Feedback given',icon:'users',color:'#9b111e',ds:'fb',fmt:'num',value:r=>r.length,route:['Employee Performance Feedback',{}]}],
donut:{title:'Goals by status',ds:'gl',by:'status',center:'goals',route:['Goal']},
trend:{title:'Appraisals & feedback per month',fmt:'num',series:[{name:'Appraisals',ds:'ap',date:'creation',color:'#15803d',type:'bar'},{name:'Feedback',ds:'fb',date:'creation',color:'#9b111e',type:'bar'}]},
bars:{title:'Top scores',ds:'ap',by:'employee_name',val:'final_score',fmt:'num',top:8,route:['Appraisal']},
list:{title:'Goals in progress',ds:'gl',filter:x=>x.status!=='Completed',sort:(a,b)=>(b.progress||0)-(a.progress||0),top:6,empty:'No goals set yet — create goals to track progress',l1:x=>x.goal_name||x.name,l2:x=>x.employee_name||'',v:x=>(x.progress||0)+'%'}});
return CONFIG;
};

FutureCockpit.configs.recruitment = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=({title:'TALENT ACQUISITION',subtitle:'Openings, applicants, interviews and offers',
data:{jo:{dt:'Job Opening',fields:['name','job_title','designation','status','posted_on'],filters:[]},ja:{dt:'Job Applicant',fields:['name','applicant_name','job_title','status','source','creation'],filters:[]},iv:{dt:'Interview',fields:['name','job_applicant','status','scheduled_on'],filters:[]},of:{dt:'Job Offer',fields:['name','status','offer_date'],filters:[]}},
kpis:[{label:'Open positions',icon:'target',ds:'jo',fmt:'num',value:r=>r.filter(x=>x.status==='Open').length,route:['Job Opening',{status:'Open'}]},
{label:'Applicants',icon:'users',color:'#475569',ds:'ja',fmt:'num',value:r=>r.length,spark:{date:'creation'},route:['Job Applicant',{}]},
{label:'Interviews scheduled',icon:'cal',color:'#d97706',ds:'iv',fmt:'num',value:r=>r.filter(x=>x.scheduled_on>=TD).length,route:['Interview',{}]},
{label:'Offers made',icon:'check',color:'#15803d',ds:'of',fmt:'num',value:r=>r.length,note:r=>r.filter(x=>x.status==='Accepted').length+' accepted',route:['Job Offer',{}]}],
trend:{title:'Applicants per month',fmt:'num',series:[{name:'Applicants',ds:'ja',date:'creation',color:'#475569',type:'bar'}]},
donut:{title:'Applicant status',ds:'ja',by:'status',center:'applicants',route:['Job Applicant']},
bars:{title:'Applicants by source',ds:'ja',by:'source',top:8,fmt:'num',route:['Job Applicant']},
list:{title:'Upcoming interviews',ds:'iv',filter:x=>x.scheduled_on>=TD,sort:(a,b)=>a.scheduled_on.localeCompare(b.scheduled_on),top:6,empty:'No interviews scheduled',l1:x=>x.job_applicant,l2:x=>frappe.datetime.str_to_user(x.scheduled_on),v:x=>x.status}});
return CONFIG;
};

FutureCockpit.configs.hr = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const QS=TD.slice(0,5)+String(Math.floor((+TD.slice(5,7)-1)/3)*3+1).padStart(2,'0')+'-01',PQ=frappe.datetime.add_months(QS,-3),inToday=x=>x.from_date<=TD&&x.to_date>=TD,dept=x=>(x.department||'Not set').replace(/ - [A-Z0-9]+$/,'');
const CONFIG=({title:'HR · PEOPLE OVERVIEW',subtitle:'Headcount, joiners and leavers, today\'s attendance and leave, open positions',
data:{emp:{dt:'Employee',fields:['name','employee_name','status','department','employment_type','date_of_joining','relieving_date'],filters:[]},
la:{dt:'Leave Application',fields:['name','employee_name','leave_type','from_date','to_date','status','total_leave_days'],filters:[['docstatus','<',2],['to_date','>=',D(TD,-30)]]},
ci:{dt:'Employee Checkin',fields:['name','employee','time'],filters:[['time','>=',TD]]},
jo:{dt:'Job Opening',fields:['name','job_title','status'],filters:[['status','=','Open']]}},
kpis:[{label:'Active employees',icon:'users',ds:'emp',fmt:'num',value:r=>r.filter(x=>x.status==='Active').length,note:r=>r.filter(x=>x.status!=='Active').length+' inactive / left',route:['Employee',{status:'Active'}]},
{label:'Joined this quarter',icon:'bolt',color:'#15803d',ds:'emp',fmt:'num',value:r=>r.filter(x=>x.date_of_joining>=QS).length,note:r=>r.filter(x=>x.date_of_joining>=PQ&&x.date_of_joining<QS).length+' last quarter',spark:{date:'date_of_joining'},route:['Employee',{date_of_joining:['>=',QS]}]},
{label:'Left this quarter',icon:'alert',color:'#c2410c',ds:'emp',fmt:'num',value:r=>r.filter(x=>x.relieving_date>=QS).length,note:r=>r.filter(x=>x.relieving_date>=PQ&&x.relieving_date<QS).length+' last quarter',route:['Employee',{relieving_date:['>=',QS]}]},
{label:'Checked in today',icon:'clock',color:'#2563eb',ds:'ci',fmt:'num',value:r=>new Set(r.map(x=>x.employee)).size,note:r=>r.length+' punches today',route:['Employee Checkin',{time:['>=',TD]}]},
{label:'On leave today',icon:'cal',color:'#7c3aed',ds:'la',fmt:'num',value:r=>r.filter(x=>x.status==='Approved'&&inToday(x)).length,route:['Leave Application',{status:'Approved',to_date:['>=',TD]}]},
{label:'Leave to approve',icon:'doc',color:'#d97706',ds:'la',fmt:'num',value:r=>r.filter(x=>x.status==='Open').length,route:['Leave Application',{status:'Open'}]},
{label:'Open positions',icon:'target',color:'#0f766e',ds:'jo',fmt:'num',value:r=>r.length,route:['Job Opening',{status:'Open'}]}],
trend:{title:'Joined vs left · 12 months',fmt:'num',series:[{name:'Joined',ds:'emp',date:'date_of_joining',color:'#15803d',type:'bar'},{name:'Left',ds:'emp',date:'relieving_date',color:'#9b111e',type:'bar'}],route:['Employee',{}]},
donut:{title:'Active staff by employment type',ds:'emp',filter:x=>x.status==='Active',by:'employment_type',center:'staff',route:['Employee',{status:'Active'}]},
bars:{title:'Headcount by department',ds:'emp',filter:x=>x.status==='Active',by:dept,top:8,fmt:'num',keepNotSet:true,route:b=>frappe.set_route('List','Employee')},
list:{title:'Away today',ds:'la',filter:x=>x.status==='Approved'&&inToday(x),top:7,empty:'Nobody on leave today',l1:x=>x.employee_name,l2:x=>(x.leave_type||'')+' · '+frappe.datetime.str_to_user(x.from_date)+' – '+frappe.datetime.str_to_user(x.to_date),v:x=>(+x.total_leave_days||0)+' d'}});
return CONFIG;
};

FutureCockpit.configs.education = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const AY=r=>{const y=r.map(x=>x.academic_year).filter(Boolean).sort();return y.length?y[y.length-1]:'';};
const CONFIG=({title:'EDUCATION · ADMISSIONS & PROGRAMS',subtitle:'Students, enrolments by program and year, fees billed and outstanding',refresh:300,
data:{pe:{dt:'Program Enrollment',fields:['name','student','student_name','program','academic_year','enrollment_date'],filters:[['docstatus','=',1]]},
st:{dt:'Student',fields:['name','enabled','gender'],filters:[]},
si:{dt:'Sales Invoice',fields:['name','customer_name','status','base_grand_total','outstanding_amount','posting_date'],filters:[['docstatus','=',1],['is_return','=',0],['posting_date','>=',Y12]]}},
kpis:[{label:'Active students',icon:'users',ds:'st',fmt:'num',value:r=>r.filter(x=>+x.enabled).length,note:r=>r.length.toLocaleString()+' students in all',route:['Student',{enabled:1}]},
{label:'Enrolments',icon:'doc',color:'#2563eb',ds:'pe',fmt:'num',value:r=>r.length,note:r=>{const y=AY(r);return y?r.filter(x=>x.academic_year===y).length.toLocaleString()+' in '+y:'';},route:['Program Enrollment',{docstatus:1}]},
{label:'Enrolled this month',icon:'bolt',color:'#15803d',ds:'pe',fmt:'num',value:r=>r.filter(x=>x.enrollment_date>=MS).length,spark:{date:'enrollment_date'},route:['Program Enrollment',{enrollment_date:['>=',MS]}]},
{label:'Programs running',icon:'target',color:'#7c3aed',ds:'pe',fmt:'num',value:r=>new Set(r.map(x=>x.program)).size,note:()=>'with at least one enrolment',route:['Program',{}]},
{label:'Fees billed (12m)',icon:'cash',color:'#9b111e',ds:'si',fmt:'money',value:r=>S(r,'base_grand_total'),spark:{date:'posting_date',val:'base_grand_total'},route:['Sales Invoice',{docstatus:1}]},
{label:'Fees outstanding',icon:'alert',color:'#c2410c',ds:'si',fmt:'money',value:r=>S(r,'outstanding_amount'),note:r=>r.filter(x=>x.status==='Overdue').length+' overdue invoices',route:['Sales Invoice',{status:['in',['Unpaid','Overdue','Partly Paid']]}]}],
trend:{title:'Enrolments per month · 12 months',fmt:'num',series:[{name:'Enrolments',ds:'pe',date:'enrollment_date',color:'#9b111e',type:'bar'}],route:['Program Enrollment',{docstatus:1}]},
donut:{title:'Enrolments by academic year',ds:'pe',by:'academic_year',center:'enrolments',route:['Program Enrollment',{docstatus:1}]},
bars:{title:'Top programs by enrolment',ds:'pe',by:'program',top:8,fmt:'num',route:['Program Enrollment',{docstatus:1}]},
list:{title:'Latest enrolments',ds:'pe',sort:(a,b)=>(b.enrollment_date||'').localeCompare(a.enrollment_date||''),top:7,l1:x=>x.student_name||x.student,l2:x=>(x.program||'')+' · '+frappe.datetime.str_to_user(x.enrollment_date),v:x=>x.academic_year||''}});
return CONFIG;
};

FutureCockpit.configs.gst = () => {
const TD=frappe.datetime.get_today(),YS=TD.slice(0,4)+'-01-01',MS=TD.slice(0,7)+'-01',Y12=frappe.datetime.add_months(MS,-11),M1=frappe.datetime.add_months(MS,-1),S=(r,f)=>r.reduce((a,x)=>a+(+(typeof f==='function'?f(x):x[f])||0),0),D=(d,n)=>frappe.datetime.add_days(d,n),DD=(a,b)=>frappe.datetime.get_diff(a,b);
const CONFIG=({title:'GST INDIA COMPLIANCE',subtitle:'Output vs input GST, e-invoice and e-waybill status, return filing',
data:{si:{dt:'Sales Invoice',fields:['name','customer','posting_date','base_net_total','base_total_taxes_and_charges','einvoice_status','e_waybill_status','gst_category'],filters:[['docstatus','=',1],['posting_date','>=',Y12]]},pi:{dt:'Purchase Invoice',fields:['name','supplier','posting_date','base_net_total','base_total_taxes_and_charges','gst_category'],filters:[['docstatus','=',1],['posting_date','>=',Y12]]},rl:{dt:'GST Return Log',fields:['name','return_type','return_period','filing_status','generation_status','filing_date','gstin','modified'],filters:[]}},
kpis:[{label:'Output GST this year',icon:'shield',ds:'si',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=YS),'base_total_taxes_and_charges'),spark:{date:'posting_date',val:'base_total_taxes_and_charges'},route:['Sales Invoice',{docstatus:1}]},
{label:'Input GST this year',icon:'shield',color:'#2563eb',ds:'pi',fmt:'money',value:r=>S(r.filter(x=>x.posting_date>=YS),'base_total_taxes_and_charges'),spark:{date:'posting_date',val:'base_total_taxes_and_charges'},route:['Purchase Invoice',{docstatus:1}]},
{label:'e-Invoices generated',icon:'check',color:'#15803d',ds:'si',fmt:'num',value:r=>r.filter(x=>['Generated','Manually Generated'].includes(x.einvoice_status)).length,route:['Sales Invoice',{einvoice_status:'Generated'}]},
{label:'e-Invoices pending / failed',icon:'alert',color:'#c2410c',ds:'si',fmt:'num',value:r=>r.filter(x=>['Pending','Failed','Auto-Retry','Pending Cancellation'].includes(x.einvoice_status)).length,route:['Sales Invoice',{einvoice_status:'Pending'}]},
{label:'e-Waybills pending',icon:'clock',color:'#d97706',ds:'si',fmt:'num',value:r=>r.filter(x=>['Pending','Failed','Auto-Retry'].includes(x.e_waybill_status)).length,route:['Sales Invoice',{e_waybill_status:'Pending'}]},
{label:'Returns filed',icon:'doc',color:'#475569',ds:'rl',fmt:'num',value:r=>r.filter(x=>x.filing_status==='Filed').length,route:['GST Return Log',{}]}],
trend:{title:'Output vs input GST · 12 months',fmt:'money',series:[{name:'Output GST',ds:'si',date:'posting_date',val:'base_total_taxes_and_charges',color:'#9b111e'},{name:'Input GST',ds:'pi',date:'posting_date',val:'base_total_taxes_and_charges',color:'#d97706'}]},
donut:{title:'e-Invoice status',ds:'si',by:x=>x.einvoice_status||'Not Applicable',center:'invoices',route:['Sales Invoice',{docstatus:1}],colors:{Generated:'#15803d','Manually Generated':'#9b111e',Pending:'#d97706','Auto-Retry':'#475569',Failed:'#c2410c',Cancelled:'#475569','Manually Cancelled':'#64748b','Pending Cancellation':'#be185d','Not Applicable':'#334155'}},
bars:{title:'Sales by GST category',ds:'si',by:x=>x.gst_category||'Not set',val:'base_net_total',fmt:'money',top:8,route:['Sales Invoice',{docstatus:1}]},
list:{title:'GST returns',ds:'rl',sort:(a,b)=>(b.modified||'').localeCompare(a.modified||''),top:7,l1:x=>(x.return_type||'')+' · '+(x.return_period||''),l2:x=>(x.gstin||'')+(x.filing_date?' · filed '+frappe.datetime.str_to_user(x.filing_date):''),v:x=>x.filing_status||x.generation_status||'—',pill:x=>x.generation_status==='Failed'?'action needed':''}});
return CONFIG;
};
