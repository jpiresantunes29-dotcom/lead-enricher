/* Tema: claro, escuro ou igual ao computador. A escolha manual vira
 * <html data-theme>; sem atributo, o CSS segue o computador sozinho. O script
 * inline do <head> aplica a escolha antes de a página aparecer. */
(function () {
  "use strict";
  var KEY = "le_tema";
  var OPCOES = [["light", "Claro"], ["dark", "Escuro"], ["system", "Igual ao computador"]];
  var root = document.documentElement;
  var escuro = matchMedia("(prefers-color-scheme: dark)");
  var memoria = "system";   // vale quando o navegador bloqueia o armazenamento
  var menu = null, dono = null;

  function botoes() { return document.querySelectorAll("[data-theme-toggle]"); }

  function escolha() {
    var t = memoria;
    try { t = localStorage.getItem(KEY); } catch (e) {}
    return t === "light" || t === "dark" ? t : "system";
  }

  function descricao(t) {
    if (t === "light") return "Claro";
    if (t === "dark") return "Escuro";
    return "Igual ao computador (" + (escuro.matches ? "escuro" : "claro") + " agora)";
  }

  function aplicar(t) {
    if (t === "system") root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", t);
    var texto = "Tema: " + descricao(t) + ". Mudar tema";
    botoes().forEach(function (b) {
      b.setAttribute("aria-label", texto);
      b.setAttribute("title", texto);
    });
    if (menu) {
      menu.querySelectorAll("[data-tema]").forEach(function (i) {
        i.setAttribute("aria-checked", i.getAttribute("data-tema") === t ? "true" : "false");
      });
    }
  }

  function escolher(t) {
    memoria = t;
    try {
      if (t === "system") localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, t);
    } catch (e) {}
    aplicar(t);
  }

  function fechar(devolverFoco) {
    if (!menu) return;
    var b = dono;
    menu.remove();
    menu = dono = null;
    b.setAttribute("aria-expanded", "false");
    if (devolverFoco) b.focus();
  }

  function teclas(e) {
    var itens = Array.prototype.slice.call(menu.querySelectorAll("[data-tema]"));
    var i = itens.indexOf(document.activeElement), n = null;
    if (e.key === "ArrowDown") n = (i + 1) % itens.length;
    else if (e.key === "ArrowUp") n = (i - 1 + itens.length) % itens.length;
    else if (e.key === "Home") n = 0;
    else if (e.key === "End") n = itens.length - 1;
    else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); fechar(true); return; }
    else if (e.key === "Tab") { fechar(true); return; }
    if (n === null) return;
    e.preventDefault();
    e.stopPropagation();
    itens[n].focus();
  }

  function abrir(b) {
    menu = document.createElement("div");
    dono = b;
    menu.className = "theme-menu";
    menu.setAttribute("role", "menu");
    menu.setAttribute("aria-label", "Tema");
    OPCOES.forEach(function (o) {
      var item = document.createElement("button");
      item.type = "button";
      item.className = "theme-menu-item";
      item.setAttribute("role", "menuitemradio");
      item.setAttribute("tabindex", "-1");
      item.setAttribute("data-tema", o[0]);
      item.textContent = o[1];
      item.addEventListener("click", function () { escolher(o[0]); fechar(true); });
      menu.appendChild(item);
    });
    menu.addEventListener("keydown", teclas);
    document.body.appendChild(menu);
    b.setAttribute("aria-expanded", "true");
    aplicar(escolha());

    // Abaixo do botão, alinhado à direita dele, sem sair da janela.
    var r = b.getBoundingClientRect();
    var largura = menu.offsetWidth, altura = menu.offsetHeight;
    var x = Math.min(r.right - largura, root.clientWidth - largura - 8);
    var y = r.bottom + 4;
    if (y + altura > root.clientHeight) y = r.top - altura - 4;
    menu.style.left = Math.max(8, x) + "px";
    menu.style.top = Math.max(8, y) + "px";
    menu.querySelector('[aria-checked="true"]').focus();
  }

  botoes().forEach(function (b) {
    b.setAttribute("aria-haspopup", "menu");
    b.setAttribute("aria-expanded", "false");
    b.addEventListener("click", function () {
      var aberto = dono === b;
      fechar(false);
      if (!aberto) abrir(b);
    });
  });

  document.addEventListener("click", function (e) {
    if (menu && !menu.contains(e.target) && !dono.contains(e.target)) fechar(false);
  });
  window.addEventListener("resize", function () { fechar(false); });
  // Outra aba mudou a escolha (key nula: o armazenamento foi limpo).
  window.addEventListener("storage", function (e) {
    if (e.key === KEY || e.key === null) aplicar(escolha());
  });
  // Voltar pelo histórico traz a página como estava antes.
  window.addEventListener("pageshow", function () { aplicar(escolha()); });
  var mudou = function () { aplicar(escolha()); };
  if (escuro.addEventListener) escuro.addEventListener("change", mudou);
  else escuro.addListener(mudou);

  aplicar(escolha());
})();
