"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  const form = $("login-form"), username = $("username"), password = $("password");
  const toggle = $("password-toggle"), submit = $("login-submit"), status = $("login-status");
  let pending = false;
  function redirect(path) {
    if (typeof path !== "string" || !path.startsWith("/") || path.startsWith("//") || path.includes("\\")) throw new Error("登录成功，但返回地址无效，请刷新页面。");
    const target = new URL(path, location.href);
    if (target.origin !== location.origin) throw new Error("登录成功，但返回地址无效，请刷新页面。");
    location.replace(target.href);
  }
  toggle.addEventListener("click", () => {
    const visible = password.type === "password";
    password.type = visible ? "text" : "password";
    toggle.textContent = visible ? "隐藏" : "显示";
    toggle.setAttribute("aria-label", visible ? "隐藏密码" : "显示密码");
    toggle.setAttribute("aria-pressed", String(visible));
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (pending || !form.reportValidity()) return;
    pending = true;
    form.setAttribute("aria-busy", "true");
    username.disabled = password.disabled = toggle.disabled = submit.disabled = true;
    submit.textContent = "正在登录…"; status.textContent = "正在验证登录信息…"; status.className = "status";
    try {
      const response = await fetch(new URL("./api/login", location.href), {
        method: "POST", headers: {"Content-Type": "application/json"}, credentials: "same-origin", cache: "no-store",
        body: JSON.stringify({username: username.value, password: password.value}),
      });
      const body = await response.json().catch(() => null);
      if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || (response.status === 401 ? "用户名或密码不正确。" : "暂时无法登录，请稍后重试。"));
      password.value = "";
      status.textContent = "登录成功，正在打开工作台…";
      redirect(body.data?.redirect);
    } catch (error) {
      status.textContent = error.name === "TypeError" ? "网络连接失败，请检查网络后重试。" : error.message;
      status.className = "status error";
    } finally {
      pending = false;
      form.removeAttribute("aria-busy");
      username.disabled = password.disabled = toggle.disabled = submit.disabled = false;
      submit.textContent = "登录";
    }
  });
})();
