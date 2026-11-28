try {
  if (localStorage.getItem("sayim_theme") === "dark") {
    document.documentElement.setAttribute("data-theme", "dark");
  }
} catch {
  // Depolama erişimi kısıtlıysa varsayılan temada kal
}
