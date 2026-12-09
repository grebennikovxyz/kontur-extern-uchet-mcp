"use strict";
const get = id => document.getElementById(id);
const utf8 = new TextEncoder();
function decode(value) {
  return Uint8Array.from(atob(value.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0));
}
function encode(value) {
  return btoa(String.fromCharCode(...new Uint8Array(value))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
async function start() {
  const fragment = location.hash.slice(1);
  if (!fragment) return;
  history.replaceState(null, "", location.pathname);
  if (fragment.length > 4096) throw Error();
  const {id, key, localStore} = JSON.parse(new TextDecoder().decode(decode(fragment)));
  if (!/^[0-9a-f]{32}$/.test(id)) throw Error();
  const rsa = await crypto.subtle.importKey("spki", decode(key), {name:"RSA-OAEP", hash:"SHA-256"}, false, ["encrypt"]);
  if (rsa.algorithm.modulusLength !== 3072) throw Error();
  get("status").textContent = "Введите ключ, чтобы подключить учёт к этому агенту.";
  get("storage").hidden = localStore !== true;
  get("wizard").hidden = false;
  get("encrypt").onclick = async () => {
    const token = get("token").value.trim();
    if (!/^[!-~]{1,4000}$/.test(token)) {
      get("status").textContent = "Проверьте ключ: внутри значения не должно быть пробелов или переносов строки.";
      return;
    }
    if (localStore === true && !get("local").checked) {
      get("status").textContent = "Подтвердите хранение ключа на машине, где запущен ваш агент.";
      return;
    }
    get("encrypt").disabled = true;
    try {
      const label = utf8.encode("Extern/1:" + id);
      const aes = await crypto.subtle.generateKey({name:"AES-GCM",length:256}, true, ["encrypt"]);
      const raw = await crypto.subtle.exportKey("raw", aes);
      const wrapped = await crypto.subtle.encrypt({name:"RSA-OAEP",label}, rsa, raw);
      const iv = crypto.getRandomValues(new Uint8Array(12));
      const method = localStore === true ? "L" : "S";
      const clear = utf8.encode(method + token);
      const sealed = await crypto.subtle.encrypt({name:"AES-GCM",iv,additionalData:label}, aes, clear);
      const body = new Uint8Array(iv.length + sealed.byteLength);
      body.set(iv); body.set(new Uint8Array(sealed), iv.length);
      get("code").value = ["EX1",id,encode(wrapped),encode(body)].join(".");
      get("download").href = URL.createObjectURL(new Blob([get("code").value], {type:"text/plain"}));
      get("token").value = "";
      get("wizard").hidden = true;
      get("result").hidden = false;
      get("status").textContent = "Верните этот код в тот же личный чат в течение 10 минут с момента запроса ссылки.";
    } catch {
      get("status").textContent = "Не удалось зашифровать ключ. Откройте персональную ссылку в современном браузере.";
    } finally { get("encrypt").disabled = false; }
  };
  get("copy").onclick = async () => {
    try { await navigator.clipboard.writeText(get("code").value); get("copy").textContent = "Скопировано"; }
    catch { get("code").select(); }
  };
}
start().catch(() => { get("status").textContent = "Не удалось открыть форму. Запросите новую персональную ссылку в чате."; });
