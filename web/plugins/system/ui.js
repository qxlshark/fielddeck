export const unknown='—';
export const number=n=>Number.isFinite(n)?n.toLocaleString('en-US'):unknown;
export const percent=(n,places=1)=>Number.isFinite(n)?n.toFixed(places)+'%':unknown;
export const frequency=mhz=>!mhz?unknown:mhz>=1000?(mhz/1000).toFixed(2)+' GHz':Math.round(mhz)+' MHz';

export function bytes(n,places=1){
  if(!Number.isFinite(n))return unknown;
  let i=0;
  while(n>=1024&&i<5){n/=1024;i++;}
  return n.toFixed(i===0?0:places)+' '+['B','KiB','MiB','GiB','TiB','PiB'][i];
}
export const rate=n=>Number.isFinite(n)?bytes(n)+'/s':unknown;

export function element(tag,cls,text){
  const el=document.createElement(tag);
  if(cls)el.className=cls;
  if(text!==undefined)el.textContent=text;
  return el;
}

export function bar(value,kind='cpu'){
  const track=element('span','sys-track');
  const fill=element('i','sys-'+kind);
  fill.style.width=Math.max(0,Math.min(100,value||0))+'%';
  track.append(fill);
  return track;
}

export function chart(el,records,lines,maximum){
  const end=records.at(-1)?.timestamp;
  const grid=[0,25,50,75,100].map(y=>'<path d="M0 '+y+'H600"/>').join('');
  el.innerHTML='<svg aria-hidden="true" viewBox="0 -2 600 104" preserveAspectRatio="none">'+
    '<g class="sys-gridlines">'+grid+'</g>'+lines.map(([kind,read])=>{
      let path='',fill='',x0=null,lastX=null,lastY=null;
      const finish=()=>{
        if(lastX!==null)fill+='L'+lastX+' 100H'+x0+'Z';
        lastX=null;
      };
      for(const record of records){
        const x=Math.round(600-(end-record.timestamp)/100);
        const value=read(record);
        if(x<0||!Number.isFinite(value)){finish();continue;}
        if(lastX!==null&&x-lastX>32)finish();
        const y=+(100-Math.min(100,value/maximum*100)).toFixed(2);
        if(lastX===null)x0=x;
        const edge=(lastX===null?'M':'L')+x+' '+y;
        path+=edge;fill+=edge;lastX=x;lastY=y;
      }
      const point=lastX===null?'':'<path d="M'+(lastX-1)+' '+lastY+'h1" stroke-width="4"/>';
      finish();
      return '<g class="sys-'+kind+'"><path d="'+fill+'" stroke="none" fill="currentColor" opacity=".08"/>'+
        '<path d="'+path+'" stroke-width="1.7"/>'+point+'</g>';
    }).join('')+'</svg>';
}

export function filterBox(input,onInput){
  input.addEventListener('input',()=>onInput(input.value.toLowerCase().trim()));
  input.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&input.value){input.value='';onInput('');}
  });
}

// Reuse a small number of fixed-height rows even on hosts with thousands of
// processes. Keep the scroll viewport and header controls stable between polls.
export function dataGrid(root,columns,initial,open){
  const head=element('div','sys-columns'),body=element('div','sys-scroll');
  const rows=element('div','sys-grid-rows'),empty=element('div','sys-empty');
  head.setAttribute('role','row');body.setAttribute('role','rowgroup');
  root.setAttribute('role','table');body.tabIndex=0;
  root.append(head,body);body.append(rows,empty);
  const height=27;
  let list=[],key=initial,descending=!!initial,first=-1;
  const headers=columns.map(([name,title,format,tip])=>{
    const cell=element('div','sys-col-'+name),b=element('button','',title);
    b.title=tip||'按'+title+'排序';
    cell.setAttribute('role','columnheader');cell.append(b);head.append(cell);
    b.onclick=()=>{
      descending=key===name?!descending:typeof list.find(row=>row[name]!=null)?.[name]==='number';
      key=name;body.scrollTop=0;sort();
    };
    return cell;
  });
  function sort(){
    if(key)list.sort((a,b)=>{
      const x=a[key],y=b[key];
      if(x==null||y==null)return (x==null)-(y==null);
      const d=typeof x==='number'?x-y:String(x).localeCompare(String(y));
      return descending?-d:d;
    });
    headers.forEach((cell,i)=>{
      const active=key===columns[i][0];
      cell.setAttribute('aria-sort',active?(descending?'descending':'ascending'):'none');
      cell.firstChild.textContent=columns[i][1]+(active?(descending?' ↓':' ↑'):'');
    });
    render(true);
  }
  function render(force=false){
    const start=Math.max(0,Math.floor(body.scrollTop/height)-3);
    const count=Math.max(0,Math.min(list.length-start,Math.ceil(body.clientHeight/height)+7));
    if(!force&&first===start&&count===rows.childElementCount)return;
    first=start;
    head.style.paddingRight=body.offsetWidth-body.clientWidth+'px';
    while(rows.childElementCount>count)rows.lastChild.remove();
    for(let i=0;i<count;i++){
      let row=rows.children[i];
      const record=list[start+i];
      if(!row){
        row=element('div','sys-row');row.setAttribute('role','row');
        if(open){
          row.classList.add('sys-clickable');
          row.onclick=e=>{if(!e.target.closest('button'))open(row.record);};
        }
        columns.forEach(([name],j)=>{
          const c=element('div','sys-col-'+name);c.setAttribute('role','cell');
          if(open&&j===0){
            const button=element('button');button.onclick=()=>open(row.record);
            c.append(button);
          }
          row.append(c);
        });
        rows.append(row);
      }
      row.record=record;
      row.setAttribute('aria-rowindex',String(start+i+2));
      row.style.top=(start+i)*height+'px';
      columns.forEach(([name,title,format],j)=>{
        const cell=row.children[j];
        const value=record[name],label=(format?format(value,record):value)??unknown;
        const target=cell.firstChild?.tagName==='BUTTON'?cell.firstChild:cell;
        if(target.textContent!==String(label))target.textContent=label;
        cell.title=String(label);
        if(name==='cpu'||name==='rss'){
          const share=name==='cpu'?value:record.share;
          cell.style.setProperty('--share',Math.max(0,Math.min(100,share||0))+'%');
        }
      });
    }
  }
  body.onscroll=()=>render();
  return {
    set(data,notice='没有匹配项'){
      list=data;
      root.setAttribute('aria-rowcount',list.length+1);
      rows.style.height=height*list.length+'px';
      empty.hidden=!!list.length;empty.textContent=notice;
      sort();
    },
    reset(){body.scrollTop=0;},
    resize(){render(true);}
  };
}
