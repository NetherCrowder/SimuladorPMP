(() => {
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (!timezone) return;

  const cookieName = "simulador_timezone";
  const cookie = document.cookie
    .split(";")
    .map((item) => item.trim())
    .find((item) => item.startsWith(`${cookieName}=`));
  if (cookie?.slice(cookieName.length + 1) === timezone) return;

  const secure = window.location.protocol === "https:" ? "; Secure" : "";
  document.cookie =
    `${cookieName}=${timezone}; Path=/; Max-Age=31536000; SameSite=Lax${secure}`;
  const savedCookie = document.cookie
    .split(";")
    .map((item) => item.trim())
    .find((item) => item.startsWith(`${cookieName}=`));
  if (
    savedCookie?.slice(cookieName.length + 1) === timezone &&
    document.body.dataset.requestMethod === "GET"
  ) {
    window.location.reload();
  }
})();
