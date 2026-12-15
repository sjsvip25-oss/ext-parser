'use strict';
(()=>{
 const root=document.documentElement, themes=['light','dark','oled','pink'];
 const get=(k)=>{try{return localStorage.getItem(k)}catch(_){return null}};
 const set=(k,v)=>{try{localStorage.setItem(k,v)}catch(_){}};
 const picker=document.getElementById('theme-select');
 const apply=t=>{root.dataset.theme=themes.includes(t)?t:'light';if(picker)picker.value=root.dataset.theme};
 apply(get('escritura-theme'));if(picker)picker.addEventListener('change',()=>{apply(picker.value);set('escritura-theme',picker.value)});
 const density=document.getElementById('density');if(density){density.checked=get('escritura-density')==='compact';root.dataset.density=density.checked?'compact':'comfortable';density.onchange=()=>{root.dataset.density=density.checked?'compact':'comfortable';set('escritura-density',root.dataset.density)}}
 const nav=document.getElementById('side-nav'), toggle=document.getElementById('menu-toggle');
 if(nav&&toggle){toggle.onclick=()=>{const open=nav.classList.toggle('open');toggle.setAttribute('aria-expanded',String(open))};nav.addEventListener('click',e=>{if(e.target.closest('a,button')){nav.classList.remove('open');toggle.setAttribute('aria-expanded','false')}})}
 const signout=document.getElementById('shell-logout');if(signout)signout.onclick=async()=>{signout.disabled=true;try{const r=await fetch('/api/logout',{method:'POST',headers:{'X-Escritura':'1'}});if(!r.ok)throw Error();location.replace('/login')}catch(_){alert('Não foi possível sair. Tente novamente.');signout.disabled=false}};
 const usersLink=document.querySelector('.side-nav a[href="/?view=users"]');if(usersLink){usersLink.hidden=true;fetch('/api/me',{headers:{'X-Escritura':'1'}}).then(r=>r.ok?r.json():null).then(u=>{usersLink.hidden=u?.role!=='admin'}).catch(()=>{})}
 const menu=nav?.querySelector('nav');if(menu&&!menu.querySelector('a[href="/fpa"]')){const a=document.createElement('a');a.className='nav-item';a.href='/fpa';a.textContent='▥  Inteligência financeira · FP&A';if(location.pathname==='/fpa'){a.classList.add('active');a.setAttribute('aria-current','page')}const labels=[...menu.querySelectorAll('.nav-label')];const management=labels.find(x=>x.textContent.trim()==='GESTÃO');if(management)management.after(a);else menu.append(a)}
 if(menu&&!menu.querySelector('a[href="/exports"]')){const a=document.createElement('a');a.className='nav-item';a.href='/exports';a.textContent='⇩  Exportação contábil · Domínio / XLSX';const m=[...menu.querySelectorAll('.nav-label')].find(x=>x.textContent.trim()==='GESTÃO');if(m)m.before(a);else menu.append(a)}
 const company=document.getElementById('company');if(company)company.addEventListener('change',()=>{set('escritura-company',company.value)});
 window.escrituraContext={preferredCompany:()=>new URLSearchParams(location.search).get('company')||get('escritura-company'),document:()=>new URLSearchParams(location.search).get('document')};
})();
