/* Optional Yandex Metrika (GS_METRIKA): the counter id arrives as <meta name="gs-ym"> only when YANDEX_METRIKA_ID is set on the server.
   Nothing loads until the visitor accepts the cookie notice (localStorage gs_cookie_ok=1). Goals: registration, first_generation, topup_need, topup_open, pay_start, purchase. */
(function(){
  var meta=document.querySelector('meta[name="gs-ym"]'),id=meta&&/^\d{4,12}$/.test(meta.content)?meta.content:'',on=false;
  function ok(){try{return localStorage.getItem('gs_cookie_ok')==='1'}catch(e){return false}}
  function seen(k){try{return localStorage.getItem('gs_ym_'+k)==='1'}catch(e){return false}}
  function mark(k){try{localStorage.setItem('gs_ym_'+k,'1')}catch(e){}}
  function start(){
    if(!id||on||!ok())return;
    on=true;
    window.ym=window.ym||function(){(window.ym.a=window.ym.a||[]).push(arguments)};window.ym.l=+new Date();
    var s=document.createElement('script');s.async=true;s.src='https://mc.yandex.ru/metrika/tag.js';document.head.appendChild(s);
    window.ym(Number(id),'init',{clickmap:true,trackLinks:true,accurateTrackBounce:true,webvisor:false});
  }
  /* goal(name, params, onceKey): fires only after consent; onceKey makes it fire once per browser (a repeat or a reload never double-counts). */
  function goal(name,params,once){
    if(!id||!on)return false;
    if(once&&seen(once))return false;
    window.ym(Number(id),'reachGoal',name,params||{});
    if(once)mark(once);
    return true;
  }
  window.GSMetrika={start:start,goal:goal};
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start);else start();
})();
