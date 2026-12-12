// Called with every "state" message. Shows a reload prompt when the server was updated while this page stayed open
// (e.g. a projector Stage tab that reconnected its WebSocket after a restart).

let pageBuild = null;
let banner = null;

export function handleServerHello(data) {
  if (!data || !data.build) return;
  if (pageBuild === null) {
    pageBuild = data.build;
    return;
  }
  if (data.build !== pageBuild) showUpdateBanner();
}

function showUpdateBanner() {
  if (banner) return;
  banner = document.createElement("button");
  banner.type = "button";
  banner.textContent = "🔄 มีการอัปเดตระบบ — คลิกเพื่อโหลดหน้าใหม่";
  banner.setAttribute("role", "alert");
  Object.assign(banner.style, {
    position: "fixed",
    top: "12px",
    left: "50%",
    transform: "translateX(-50%)",
    zIndex: "99999",
    padding: "10px 18px",
    border: "none",
    borderRadius: "999px",
    background: "#facc15",
    color: "#111",
    font: "600 15px/1.2 system-ui, sans-serif",
    boxShadow: "0 6px 20px rgba(0,0,0,.35)",
    cursor: "pointer",
  });
  banner.addEventListener("click", () => location.reload());
  document.body.appendChild(banner);
}
