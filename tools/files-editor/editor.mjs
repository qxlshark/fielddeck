import {EditorState} from '@codemirror/state';
import {EditorView,keymap,lineNumbers,highlightActiveLine,highlightActiveLineGutter,
  highlightSpecialChars,drawSelection} from '@codemirror/view';
import {history,defaultKeymap,historyKeymap,indentWithTab} from '@codemirror/commands';
import {bracketMatching,syntaxHighlighting,HighlightStyle,StreamLanguage} from '@codemirror/language';
import {searchKeymap,search} from '@codemirror/search';
import {tags} from '@lezer/highlight';
import {javascript,typescript,json} from '@codemirror/legacy-modes/mode/javascript';
import {python} from '@codemirror/legacy-modes/mode/python';
import {shell} from '@codemirror/legacy-modes/mode/shell';
import {yaml} from '@codemirror/legacy-modes/mode/yaml';
import {toml} from '@codemirror/legacy-modes/mode/toml';
import {xml,html} from '@codemirror/legacy-modes/mode/xml';
import {css} from '@codemirror/legacy-modes/mode/css';
import {c,cpp} from '@codemirror/legacy-modes/mode/clike';

const syntaxes=[
  [/\.(js|mjs|cjs|jsx)$/i,'JavaScript',javascript],[/\.tsx?$/i,'TypeScript',typescript],
  [/\.jsonc?$/i,'JSON',json],[/\.pyw?$/i,'Python',python],[/\.(sh|bash|zsh)$/i,'Shell',shell],
  [/\.ya?ml$/i,'YAML',yaml],[/\.toml$/i,'TOML',toml],[/\.(xml|urdf|xacro|sdf|launch|svg)$/i,'XML',xml],
  [/\.html?$/i,'HTML',html],[/\.css$/i,'CSS',css],[/\.(c|h)$/i,'C',c],[/\.(cc|cpp|hpp|cxx|cu|cuh)$/i,'C++',cpp]
];
const syntax=HighlightStyle.define([
  {tag:[tags.comment,tags.meta],color:'var(--code-comment)'},
  {tag:[tags.keyword,tags.modifier,tags.operatorKeyword],color:'var(--code-keyword)'},
  {tag:[tags.string,tags.regexp,tags.special(tags.string)],color:'var(--code-string)'},
  {tag:[tags.number,tags.bool,tags.null,tags.atom],color:'var(--code-number)'},
  {tag:[tags.function(tags.variableName),tags.propertyName,tags.attributeName],color:'var(--code-function)'},
  {tag:[tags.className,tags.typeName,tags.tagName],color:'var(--code-type)'},
  {tag:tags.invalid,color:'var(--red)'}
]);
const phrases={
  Find:'查找',Replace:'替换',next:'下一个',previous:'上一个',all:'全选','match case':'区分大小写',
  regexp:'正则表达式','by word':'全字匹配',replace:'替换','replace all':'全部替换',close:'关闭',
  'Go to line':'跳转到行',go:'跳转','current match':'当前匹配项','on line':'所在行'
};

// Keep only immutable CodeMirror state and scroll position while a pane is detached.
// An outstanding save acknowledges the exact Text submitted, even if typing continued.
export function createEditor(path,text,readOnly){
  const [,language,parser]=syntaxes.find(([pattern])=>pattern.test(path))||[null,'纯文本'];
  let state=EditorState.create({doc:text,extensions:[
    EditorState.readOnly.of(readOnly),EditorView.editable.of(!readOnly),
    EditorView.contentAttributes.of({'aria-label':path,spellcheck:'false',autocapitalize:'off',tabindex:'0'}),
    EditorState.phrases.of(phrases),EditorState.tabSize.of(4),
    history(),lineNumbers(),drawSelection(),highlightActiveLine(),highlightActiveLineGutter(),
    highlightSpecialChars(),bracketMatching(),search({top:true}),
    keymap.of([...searchKeymap,...historyKeymap,...defaultKeymap,indentWithTab]),
    syntaxHighlighting(syntax),parser?StreamLanguage.define(parser):[]
  ]});
  let saved=state.doc,scrollTop=0,scrollLeft=0,view;
  return {
    language,readOnly,
    get doc(){return state.doc;},
    get dirty(){return !saved.eq(state.doc);},
    get position(){
      const head=state.selection.main.head,line=state.doc.lineAt(head);
      return '行 '+line.number+'，列 '+(head-line.from+1);
    },
    markSaved(doc){saved=doc;},
    mount(parent,changed){
      view=new EditorView({state,parent,dispatchTransactions(transactions,current){
        current.update(transactions);
        state=current.state;
        if(transactions.some(t=>t.docChanged||t.selection))changed(transactions.some(t=>t.docChanged));
      }});
      view.scrollDOM.scrollTop=scrollTop;
      view.scrollDOM.scrollLeft=scrollLeft;
    },
    detach(){
      if(!view)return;
      scrollTop=view.scrollDOM.scrollTop;scrollLeft=view.scrollDOM.scrollLeft;
      state=view.state;view.destroy();view=null;
    }
  };
}
