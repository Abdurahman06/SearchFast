(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const form = $('kit-form');
  const money = value => new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 0}).format(value) + ' ₽';
  const date = value => new Date(value).toLocaleString('ru-RU');
  let lastResult = null, calculating = false, revision = 0;
  function add(parent, tag, text, className) { const el = document.createElement(tag); el.textContent = text; if(className) el.className = className; parent.append(el); return el; }
  function link(parent, title, url) { try { const u = new URL(url); if(!['https:', 'http:'].includes(u.protocol))return; const a = add(parent, 'a', title); a.href = u.href; a.target = '_blank'; a.rel = 'noopener noreferrer'; } catch {} }
  function values() { return Object.fromEntries([...new FormData(form)].map(([key,value]) => [key, key === 'existing_recorder' ? value.trim() : (value === '' ? null : Number(value))])); }
  function changed() { revision++; if(lastResult) { $('status').textContent = 'Параметры изменились. Пересчитайте: ниже показана предыдущая смета.'; $('status').classList.add('stale-form'); const b = $('export'); if(b)b.disabled = true; } }
  form.addEventListener('input', changed);
  form.addEventListener('change', changed);
  let voice = null;
  if(window.SearchFastVoice) voice = SearchFastVoice.attach({button:$('voice'),input:$('task'),status:$('voice-status'),form,completionMessage:'Готово. Проверьте текст и нажмите «Разобрать задачу».'});
  else { $('voice').disabled=true; }
  async function api(path, data) { const r = await fetch(path, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}); if(!r.ok) { const problem = await r.json().catch(()=>({})); const detail=Array.isArray(problem.detail) ? problem.detail.map(d=>d.msg).join(' ') : problem.detail; throw Error(detail || 'Не удалось выполнить расчёт. Попробуйте ещё раз.'); } return r; }
  $('parse').onclick = async () => {
    if(voice)voice.cancel();
    const text = $('task').value.trim(); if(!text) { $('task').focus(); return; }
    $('parse').disabled = true;
    try { const data = await (await api('/api/kit/parse', {text})).json(); for(const [key,value] of Object.entries(data.fields)) { const input = form.elements.namedItem(key); if(input)input.value = value; }
      $('parse-status').hidden=false; $('parse-status').textContent = data.warnings.join(' '); changed();
    } catch(e) { $('parse-status').hidden=false; $('parse-status').textContent=e.message; } finally { $('parse').disabled=false; }
  };
  function checks(parent, items) { for(const item of items) { const c = add(parent,'div','',`check ${item.status}`); const title=add(c,'strong',''); add(title,'span', {pass:'✓',unknown:'?',fail:'×'}[item.status],'mark'); title.append(document.createTextNode(item.name)); add(c,'p',item.detail); } }
  function bullets(parent, title, items, open=false) { const d=add(parent,'details',''); d.open=open; add(d,'summary',title); const ul=add(d,'ul',''); for(const text of items)add(ul,'li',text); return d; }
  function render(result) {
    const root=$('results'); root.replaceChildren(); $('empty').hidden=true;
    const summaries={priced:'Смета посчитана. До покупки нужно уточнить характеристики и остатки.',incomplete:'Смета неполная: для части позиций подходящих предложений нет.',blocked:'В заданных условиях комплект не собран. Причины указаны ниже.',over_budget:'Найденная покупка превышает бюджет. Необходимые позиции из сметы не убирались.'};
    $('status').textContent=summaries[result.status]; $('status').classList.remove('stale-form');
    const m=add(root,'div','','metrics');
    for(const [value,label] of [[result.requirements.cameras,'камер в задаче'],[`${result.calculation.archive_tb.toLocaleString('ru-RU')} ТБ`,'расчётный архив'],[`${result.calculation.cable_m} м`,'кабель с запасом']]) { const el=add(m,'div','','metric'); add(el,'strong',String(value)); add(el,'span',label); }
    const plans=result.plans.length?result.plans:(result.partial?[result.partial]:[]);
    for(const [index,plan] of plans.entries()) {
      const card=add(root,'article','','plan'), head=add(card,'div','','plan-head'); add(head,'h3',plan.price_complete ? (index===0?'Наименьшая найденная сумма':'Другой набор магазинов') : 'Найденная часть комплекта'); add(head,'span',`${plan.stores.length} ${plan.stores.length===1?'магазин':'магазина'}`,'badge');
      add(card,'div',money(plan.subtotal),'price'); add(card,'p',plan.price_complete?'Сумма оборудования и расходников. Монтаж и доставка не включены.':'Неполная сумма. Стоимость недостающих позиций неизвестна.','price-note');
      const unknown=plan.checks.filter(c=>c.status==='unknown');
      if(unknown.length)add(card,'p',`Совместимость не подтверждена. Требуют уточнения: ${unknown.map(c=>c.name.toLowerCase()).join('; ')}.`,'notice');
      if(plan.within_budget===true)add(card,'p',`В пределах бюджета · остаётся ${money(result.requirements.budget-plan.subtotal)} до расходов вне сметы.`,'budget');
      if(plan.over_budget)add(card,'p',`Бюджет превышен на ${money(plan.over_budget)}.`,'budget badge bad');
      if(plan.missing.length)add(card,'p','Не найдены: '+plan.missing.join(', ')+'.','missing');
      if(plan.existing_recorder)add(card,'p',`Регистратор уже есть: ${plan.existing_recorder}. Его цена не включена; диск рассчитан отдельно.`,'explanation');
      for(const row of plan.lines) {
        const el=add(card,'div','','row'), rh=add(el,'div','','row-head'); add(rh,'span',row.label); add(rh,'span',money(row.total)); add(el,'h4',row.title);
        add(el,'p',`${row.quantity} ${row.unit} × ${money(row.price)}${row.pack_size>1?` · ${row.pack_size} ${row.base_unit} в упаковке`:''}`);
        if(row.pack_size>1)add(el,'p',`Нужно ${row.required_units} ${row.base_unit}; покупаете ${row.supplied_units}; остаток ${row.supplied_units-row.required_units} ${row.base_unit}.`);
        add(el,'p',`${row.seller.name} · ${row.seller.address}`);
        add(el,'p',`Цена проверена ${date(row.offer.updated_at)}. ${row.offer.quantity==null?'Количество на складе нужно уточнить.':`В источнике: ${row.offer.quantity} ${row.unit}`}`);
        const links=add(el,'div','','row-links'); link(links,'Карточка магазина ↗',row.offer.url); link(links,'Источник характеристик ↗',row.profile.source);
        const detail=add(el,'details',''); add(detail,'summary','Почему эта позиция'); add(detail,'p',`${row.profile.source_name}: ${row.profile.evidence}`);
      }
      const detail=add(card,'details',''); detail.open=true; add(detail,'summary','Проверки комплекта · неизвестное требует уточнения'); checks(detail,plan.checks);
      add(card,'p','Перед покупкой подтвердите количество у продавцов и совместную работу выбранных камер и регистратора. Наличие на сайте не является резервированием.','hint');
    }
    if(result.rejected_checks.length) { const d=add(root,'details',''); d.open=!plans.length; add(d,'summary',plans.length?'Почему часть вариантов отклонена':'Что мешает собрать комплект'); checks(d,result.rejected_checks); }
    if(!plans.length) { const box=add(root,'div','','blocked'); add(box,'h3','Измените условия или расширьте набор проверенных моделей'); add(box,'p','Приложение не подменяет недостающее оборудование похожими товарами.','explanation'); }
    bullets(root,'Что заложено в расчёт',result.assumptions);
    bullets(root,'Что ещё предусмотреть на объекте',result.exclusions,true);
    const toolbar=add(root,'div','','toolbar'); const download=add(toolbar,'button','Скачать смету .txt','secondary'); download.id='export'; download.type='button';
    download.onclick=()=>{ const blob=new Blob(['\ufeff'+estimate(result)],{type:'text/plain;charset=utf-8'}); const url=URL.createObjectURL(blob), a=document.createElement('a'); a.href=url; a.download='SearchFast-смета.txt'; document.body.append(a); a.click(); a.remove(); setTimeout(()=>URL.revokeObjectURL(url),1000); };
    add(root,'p',`${result.scope_note} Рассмотрено предложений: ${result.coverage.eligible_offers}; моделей в базе характеристик: ${result.coverage.profiled_models}. Расчёт: ${result.elapsed_ms} мс · ${date(result.generated_at)}.`,'coverage');
  }
  function estimate(r) {
    // The text is attached by the server to this exact snapshot; downloading never silently refreshes prices.
    return r.estimate;
  }
  async function calculate(event) {
    if(event)event.preventDefault(); if(calculating||!form.reportValidity())return;
    const version=revision; calculating=true; $('calculate').disabled=true; $('status').textContent='Считаем позиции и проверяем ограничения…';
    try { const data=await(await api('/api/kit',values())).json(); lastResult=data; render(data); if(version!==revision)changed(); if(window.innerWidth<761)$('result-heading').scrollIntoView({behavior:'smooth',block:'start'}); }
    catch(e) { $('status').textContent=e.message; if(lastResult)$('status').textContent+=' Ниже — предыдущая смета.'; }
    finally { calculating=false; $('calculate').disabled=false; }
  }
  form.addEventListener('submit',calculate);
  $('example').onclick=()=>{ form.reset(); changed(); form.requestSubmit(); };
})();
