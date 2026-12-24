// Registration, command and editor tests. DOM interactions are covered by dev_plugins_browser.mjs.
import assert from 'node:assert/strict';
import {pluginHost} from '../web/plugin-host.js';
import {leaves,presets,types} from '../web/model.js';
import {createEditor} from '../web/plugins/files/editor.js';

const caps={terminal:['terminal.run'],files:['files.read','files.write']};
globalThis.location={origin:'https://localhost'};
globalThis.document={head:{append(){}},createElement:()=>({})};
for(const names of [['files'],['terminal'],['terminal','files'],['files','terminal']]){
  delete presets.developer;
  delete types.terminal;delete types.files;
  const messages=[],opened=[];
  let online=true;
  const host=pluginHost({apiVersion:1,plugins:Object.fromEntries(names.map(name=>[name,caps[name]]))},{
    notify:assert.fail,paneType:()=>'files',extension:()=>({}),
    openPane(type,{title,beforeOpen,params}){
      const id='test-'+opened.length;
      if(beforeOpen?.(id)===false)throw Error('offline');
      opened.push({type,title,id,params});
      return id;
    },
    send(msg){if(!online)return false;messages.push(msg);return true;},
    request:async op=>op==='tasks'?{tasks:[{type:'bash',title:'Sample',command:'printf task'}]}:
      {entries:[{path:'/sample.py',type:'file'}]}
  });
  await host.load();
  assert.deepEqual(host.failures,[]);
  assert.deepEqual([...host.panes.keys()],names);
  assert.deepEqual(leaves(presets.developer[2]()).map(n=>n.type),names.length===1?names:['terminal','files']);
  assert.equal(host.providers.has('?'),names.includes('files'));
  assert.equal(host.providers.has('>'),names.includes('terminal'));
  if(host.providers.has('?')){
    const result=await host.providers.get('?').query('sample');
    result.rows[0].action();
    assert.deepEqual(opened.at(-1).params,{path:'/sample.py',type:'file'});
  }
  if(host.providers.has('>')){
    const command=host.providers.get('>').query('printf raw')[0];
    const task=(await host.tasks[0]())[0];
    const a=command.action(),b=task.action();
    assert.notEqual(a,b);
    assert.deepEqual(messages.map(m=>m.command),['printf raw','printf task']);
    assert(!JSON.stringify(opened).includes('printf'));
    host.emit('message',{op:'pty-open',id:a});
    host.emit('visibility',[]);
    assert.equal(messages.length,2);
    host.emit('release',a,'terminal');
    assert.deepEqual(messages.at(-1),{op:'pty-close',id:a});
    host.emit('disconnect');host.emit('connect');
    assert.equal(messages.length,3);
    online=false;
    assert.throws(()=>command.action(),/offline/);
    online=true;
    command.action();
    assert.equal(messages.length,4);
  }
}
const editor=createEditor('sample.py','line one\r\nline two\r\n',false);
assert.equal(editor.language,'Python');
assert.equal(editor.doc.toString(),'line one\nline two\n');
assert(!editor.dirty);
console.log('PASS: independent developer plugins and loading order, search, commands, no replay and CodeMirror state');
