/* Render untrusted Agent text with a restricted, non-interactive HTML vocabulary. */
(function () {
  const tags = new Set('P BR HR H1 H2 H3 H4 H5 H6 STRONG B EM I DEL S BLOCKQUOTE UL OL LI PRE CODE TABLE THEAD TBODY TR TH TD A'.split(' '));
  const escape = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  // Some exported messages escape every Markdown delimiter. Only normalize when
  // multiple block-level indicators agree; ordinary Markdown escapes remain intact.
  function normalize(value) {
    const s = String(value ?? '').replace(/\r\n?/g, '\n');
    const indicators = s.split('\n').filter(l => /^\s*(?:\\\*\\\*|\\[-#]|\d+\\\.|\\\|)/.test(l));
    if (indicators.length < 3 || !/\\\*\\\*|\\\|/.test(s)) return s;
    let fenced = false;
    return s.split('\n').map(line => {
      if (/^\s*(?:```|~~~|\\`\\`\\`)/.test(line)) { fenced = !fenced; return line.replace(/\\`/g,'`'); }
      if (fenced) return line;
      return line.replace(/&(?:#x20|#32|nbsp);/gi,' ').replace(/\\([`*_|#.!\-\[\]()])/g,'$1');
    }).join('\n');
  }
  function safeCopy(src, dest) {
    for (const child of src.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) { dest.append(document.createTextNode(child.textContent)); continue; }
      if (child.nodeType !== Node.ELEMENT_NODE) continue;
      if (!tags.has(child.tagName)) { dest.append(document.createTextNode(child.textContent || '')); continue; }
      // Links are text-only: no external requests or navigation from model output.
      const el = document.createElement(child.tagName === 'A' ? 'span' : child.tagName.toLowerCase());
      if (child.tagName === 'OL' && /^\d{1,7}$/.test(child.getAttribute('start') || '')) el.setAttribute('start',child.getAttribute('start'));
      if (child.tagName === 'CODE' && /^language-[\w+-]{1,32}$/.test(child.className)) el.className=child.className;
      safeCopy(child, el);
      if (child.tagName === 'TABLE') { const wrap = document.createElement('div'); wrap.className='md-table'; wrap.append(el); dest.append(wrap); }
      else dest.append(el);
    }
  }
  window.renderAgentMarkdown = function(value) {
    const root=document.createElement('div'); root.className='markdown-body';
    const text=String(value ?? '');
    try {
      if (!window.marked || text.length > 250000) throw new Error('Markdown unavailable or oversized');
      const renderer=new window.marked.Renderer();
      renderer.html = html => escape(html);
      renderer.image = (_href,_title,alt) => escape(alt || '[图片]');
      renderer.link = (_href,_title,label) => `<span>${label}</span>`;
      const template=document.createElement('template');
      template.innerHTML=window.marked.parse(normalize(text),{renderer,gfm:true,breaks:true,mangle:false,headerIds:false});
      safeCopy(template.content,root);
    } catch (_) { root.classList.add('markdown-plain'); root.textContent=text; }
    return root;
  };
})();
