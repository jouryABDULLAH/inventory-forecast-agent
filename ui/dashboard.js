const branchLabels = {Riyadh:'الرياض', Jeddah:'جدة', Dammam:'الدمام', Madinah:'المدينة', Qassim:'القصيم'};
const productLabels = {'SKU-1001':'حليب طازج كامل الدسم 1 لتر', 'SKU-1002':'مياه معبأة 12×600 مل', 'SKU-1003':'أرز بسمتي 5 كغ', 'SKU-1004':'زيت دوار الشمس 1.8 لتر', 'SKU-1005':'تمر سكري 1 كغ', 'SKU-1006':'قهوة عربية بالهيل 500 غ', 'SKU-1007':'مسحوق غسيل 3 كغ', 'SKU-1008':'زعفران فاخر 2 غ', 'SKU-1009':'غلاية كهربائية 1.7 لتر', 'SKU-1010':'سجادة صلاة فاخرة'};
const stateLabels = {deficit:'عجز', surplus:'فائض', balanced:'متوازن', slow_moving:'بطيء الحركة', non_moving:'راكد', draft:'مسودة', executed:'منفذ', transfers_executed:'التحويلات فقط', rejected:'مرفوض', pending:'قيد التحويل', in_transit:'قيد التوريد', received:'مستلم'};
const num = value => value == null ? '—' : new Intl.NumberFormat('en-US', {maximumFractionDigits:1}).format(value);
const labelBranch = value => branchLabels[value] || value;
const labelProduct = (sku, name) => productLabels[sku] || name || sku;
function el(tag, text, className) {const node = document.createElement(tag); if (text != null) node.textContent = text; if(className) node.className = className; return node;}
function badge(key, text) {return el('span', text ?? stateLabels[key] ?? key, 'badge '+key);}
function productCell(sku, name) {const cell = el('div', labelProduct(sku, name), 'product'); cell.append(el('small', sku)); return cell;}
function card(title, ...extra) {
  const section = el('section', null, 'card'), head = el('div', null, 'card-head');
  head.append(el('h3', title), ...extra); section.append(head); return section;
}
function analysisTable(container, headers, rows, numeric = []) {
  const table = el('table'), head = table.createTHead().insertRow(), body = table.createTBody();
  headers.forEach(h => head.append(el('th',h)));
  rows.forEach(row => {const tr = body.insertRow(); row.forEach((value, i) => {const td = tr.insertCell(); if(numeric.includes(i)) td.className = 'num'; if(value instanceof Node) td.append(value); else td.textContent = value ?? '—';});});
  if(rows.length) container.append(table); else container.append(el('p','لا توجد سجلات ضمن النطاق المحدد.','empty'));
  return table;
}
let dashboardRequest;
async function loadDashboard() {
  dashboardRequest?.abort(); dashboardRequest = new AbortController(); const controller = dashboardRequest;
  const query = new URLSearchParams();
  for (const name of ['branch_id','product_id','forecast_period','start_date','end_date']) {const value = $('filter-'+name).value; if(value) query.set(name,value);}
  $('dashboard-status').textContent = 'جار تحميل المبيعات والمخزون…'; $('dashboard-content').replaceChildren();
  try {
    const response = await fetch('/api/dashboard/analysis?'+query, {signal:controller.signal}), data = await response.json();
    if(!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'تعذر تحميل التحليل. تحقق من الفلاتر.');
    for (const [name, options] of [['branch_id', data.branches.map(b=>[b,labelBranch(b)])], ['product_id',data.products.map(p=>[p.sku,labelProduct(p.sku,p.name)])]]) {
      const select=$('filter-'+name), selected=select.value; select.replaceChildren(new Option('الكل',''),...options.map(([v,t])=>new Option(t,v))); select.value=selected;
    }
    for(const name of ['start_date','end_date']) {const input=$('filter-'+name); input.min=data.data_range[0]; input.max=data.data_range[1]; if(!input.value) input.value=data.filters_used[name];}
    $('dashboard-status').replaceChildren(...[
      `المبيعات حتى ${data.data_range[1]}`,
      `فترة التحليل ${data.filters_used.start_date} — ${data.filters_used.end_date}`,
      `تحديث المخزون ${new Date(data.refreshed_at).toLocaleTimeString('en-GB')}`,
    ].map(text => el('span', text, 'chip')));

    const content=$('dashboard-content'), metrics=el('div',null,'metrics'); content.append(metrics);
    for(const [key,title] of [['deficits','أصناف × فروع بها عجز'],['drafts','مقترحات مسودة للفرع'],['incoming','وحدات الشحنات المسجلة قيد التوريد'],['slow_moving','أصناف × فروع بطيئة أو راكدة']]) {const metric=el('div',null,'metric '+key); metric.append(el('strong',num(data.kpis[key])),el('span',title)); metrics.append(metric);}
    content.append(el('p','الوارد مفترض وصوله خلال فترة التغطية . بطء الحركة يعتمد على المخزون المتاح الحالي فقط (أكثر من 60 يوماً).','dashboard-note'));

    const legend=el('div',null,'legend');
    for(const key of ['deficit','surplus','balanced']) {const item=el('span',null,'stock-cell '+key); item.style.cssText='width:auto;min-width:0;padding:2px 10px'; item.append(el('i',null,'dot'),stateLabels[key]); legend.append(item);}
    legend.append(el('span','الأرقام = أيام التغطية مع الوارد'));
    const stock=card('حالة المخزون حسب الصنف والفرع', legend); content.append(stock);
    const grid=el('div',null,'dashboard-table'), detail=el('div',null,'cell-detail'), branches=[...new Set(data.rows.map(r=>r.branch))].sort(), products=data.products.filter(p=>data.rows.some(r=>r.sku===p.sku));
    detail.hidden=true;
    function showDetail(row, product, button) {
      grid.querySelectorAll('.stock-cell[aria-pressed="true"]').forEach(b=>b.setAttribute('aria-pressed','false'));
      button.setAttribute('aria-pressed','true');
      const title=el('h4',`${labelProduct(product.sku,product.name)} · ${labelBranch(row.branch)} `); title.append(badge(row.status)); if(row.movement_status) title.append(' ',badge(row.movement_status));
      const list=el('dl');
      for(const [key,label] of [['future_coverage_days','التغطية مع الوارد (يوم)'],['available_stock','المتاح'],['incoming_qty','الوارد'],['average_daily_units_sold','متوسط المبيعات اليومي'],['expected_demand_units','الطلب المتوقع'],['projected_balance','الفائض / العجز المتوقع']]) {
        const value = key==='projected_balance' && row[key]==null ? 'متوازن ضمن هامش الدقة' : num(row[key]);
        const item=el('div'); item.append(el('dt',label),el('dd',value)); list.append(item);
      }
      detail.replaceChildren(title,list); detail.hidden=false;
    }
    const table=analysisTable(grid,['الصنف',...branches.map(labelBranch)], products.map(p=>[productCell(p.sku,p.name),...branches.map(branch=>{
      const row=data.rows.find(r=>r.branch===branch && r.sku===p.sku); if(!row) return '—';
      const button=el('button',null,'stock-cell '+row.status); button.type='button'; button.setAttribute('aria-pressed','false');
      button.title=stateLabels[row.status]+(row.movement_status ? ' · '+stateLabels[row.movement_status] : '');
      button.append(el('b',num(row.future_coverage_days)+' يوم'));
      if(row.movement_status) button.append(el('span',stateLabels[row.movement_status],'tag'));
      button.onclick=()=>showDetail(row,p,button);
      return button;
    })]));
    table.classList.add('stock-grid');
    stock.append(grid, detail);
    const ask=el('button','ناقش هذا النطاق مع الوكيل','outline ask'); ask.onclick=()=>{selectTab('chat'); $('prompt').value=`راجع احتياج ${data.filters_used.branch_id ? 'فرع '+data.filters_used.branch_id : 'جميع الفروع'} ${data.filters_used.product_id || 'لجميع الأصناف'} لمدة ${data.filters_used.forecast_period} يوماً، بناءً على مبيعات ${data.filters_used.start_date} إلى ${data.filters_used.end_date}.`; $('prompt').focus();};
    stock.querySelector('.card-head').append(ask);

    const proposalsCard=card('آخر المقترحات المحفوظة'), proposals=el('div',null,'dashboard-table'); proposalsCard.append(proposals); content.append(proposalsCard);
    analysisTable(proposals,['المقترح','الحالة','الفرع','الفترة التاريخية','التغطية (يوم)','البنود'],data.proposals.map(p=>{
      const details=el('details'), summary=el('summary',`${p.payload.transfers.length} تحويل · ${p.payload.purchase_orders.length} طلب شراء`); details.append(summary);
      details.append(el('h5','التحويلات'));
      analysisTable(details,['الصنف','من','إلى','الكمية','سبب التحويل'],p.payload.transfers.map(t=>[labelProduct(t.sku,t.product),labelBranch(t.from_branch),labelBranch(t.to_branch),num(t.quantity),t.source_reason]),[3]);
      details.append(el('h5','طلبات الشراء'));
      analysisTable(details,['الصنف','الفرع','الكمية','أساس الحساب'],p.payload.purchase_orders.map(o=>[labelProduct(o.sku,o.product),labelBranch(o.branch),num(o.quantity),o.basis_text]),[2]);
      return [el('b',p.id),badge(p.status),p.branch_scope==='all branches'?'جميع الفروع':labelBranch(p.branch_scope),p.period_start+' — '+p.period_end,num(p.horizon_days),details];
    }),[4]);

    const toggle=el('input'); toggle.type='checkbox'; const toggleLabel=el('label',' عرض المستلم أيضاً','switch'); toggleLabel.prepend(toggle);
    const shipmentsCard=card('الشحنات المسجلة', toggleLabel), shipments=el('div',null,'dashboard-table'); shipmentsCard.append(shipments); content.append(shipmentsCard);
    function renderShipments(){shipments.replaceChildren(); analysisTable(shipments,['النوع','المقترح','الصنف','من','إلى','الكمية','الحالة'],data.shipments.filter(r=>toggle.checked || r.status!=='received').map(r=>[badge(r.kind, r.kind==='order'?'شراء':'تحويل'),r.proposal_id,labelProduct(r.sku,r.product_name),r.kind==='order'?'المورد':labelBranch(r.from_branch),labelBranch(r.destination),num(r.quantity),badge(r.status)]),[5]);}
    toggle.onchange=renderShipments; renderShipments();
  } catch(error) {if(error.name!=='AbortError') $('dashboard-status').textContent=error.message;}
}
$('dashboard-filters').onsubmit=event=>{event.preventDefault();loadDashboard();};
