/**
 * PANEL ADMIN - Gestión de Autos, Moderación y Conexión Facebook KIPUSTOCK
 */
(() => {
  const admState = {
    modFilter: "Pendiente",
    uploadedPhotos: [],
    taxonomy: null,
    listingsMap: {},
    editingId: null,
  };

  function esc(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function populateSelect(id, options) {
    const el = document.getElementById(id);
    if (!el) return;
    el.innerHTML = (options || [])
      .map((o) => `<option value="${esc(o)}">${esc(o)}</option>`)
      .join("");
  }

  async function copyText(text, label) {
    try {
      await navigator.clipboard.writeText(text);
      alert(`✅ ${label} copiado al portapapeles.`);
    } catch {
      prompt(`Copia manualmente (${label}):`, text);
    }
  }

  async function loadFacebookConfig() {
    try {
      const res = await fetch("/api/admin/facebook/config");
      const cfg = res.ok ? await res.json() : await (await fetch("/api/store/config")).json();
      const nameEl = document.getElementById("cfgFbPageName");
      const urlEl = document.getElementById("cfgFbPageUrl");
      const msgEl = document.getElementById("cfgFbMessengerUrl");
      const idEl = document.getElementById("cfgFbPageId");
      const autoEl = document.getElementById("cfgFbAutoPublish");
      const tokBadge = document.getElementById("fbTokenStatusBadge");
      const openLink = document.getElementById("adminFbOpenLink");

      if (nameEl) nameEl.value = cfg.facebook_page_name || "KIPUSTOCK";
      if (urlEl) urlEl.value = cfg.facebook_page_url || "https://www.facebook.com/profile.php?id=61596778756883";
      if (msgEl) msgEl.value = cfg.facebook_messenger_url || "https://m.me/61596778756883";
      if (idEl) idEl.value = cfg.facebook_page_id || "61596778756883";
      if (autoEl) autoEl.checked = Boolean(cfg.facebook_auto_publish);
      if (openLink && cfg.facebook_page_url) openLink.href = cfg.facebook_page_url;
      if (tokBadge) {
        if (cfg.has_token) {
          tokBadge.textContent = `✅ Token guardado (${cfg.masked_token || "***"})`;
          tokBadge.style.color = "#34d399";
        } else {
          tokBadge.textContent = "⚠️ Falta Page Access Token";
          tokBadge.style.color = "#f59e0b";
        }
      }
    } catch (e) {}
  }

  async function saveFacebookConfig(e) {
    e.preventDefault();
    const tokenInput = document.getElementById("cfgFbPageToken");
    const payload = {
      facebook_page_name: document.getElementById("cfgFbPageName").value.trim() || "KIPUSTOCK",
      facebook_page_url: document.getElementById("cfgFbPageUrl").value.trim() || null,
      facebook_messenger_url: document.getElementById("cfgFbMessengerUrl").value.trim() || null,
      facebook_page_id: document.getElementById("cfgFbPageId").value.trim() || null,
      facebook_auto_publish: document.getElementById("cfgFbAutoPublish").checked,
    };
    if (tokenInput && tokenInput.value.trim()) {
      payload.facebook_page_access_token = tokenInput.value.trim();
    }

    const res = await fetch("/api/admin/facebook/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      if (tokenInput) tokenInput.value = "";
      await loadFacebookConfig();
      alert("✅ Configuración de Facebook KIPUSTOCK guardada.");
    } else {
      alert("❌ Inicia sesión como administrador para guardar la configuración.");
    }
  }

  async function testFacebookConnectionUI() {
    const box = document.getElementById("fbTestResultBox");
    const btn = document.getElementById("btnTestFbConnection");
    if (btn) btn.disabled = true;
    if (box) {
      box.style.display = "block";
      box.style.background = "rgba(56,189,248,0.12)";
      box.style.color = "#7dd3fc";
      box.textContent = "🔌 Probando conexión con Meta Graph API...";
    }
    try {
      const res = await fetch("/api/admin/facebook/test", { method: "POST" });
      const data = await res.json();
      if (box) {
        if (data.ok) {
          box.style.background = "rgba(16,185,129,0.16)";
          box.style.color = "#6ee7b7";
          box.textContent = `✅ ¡Conectado correctamente a la página "${data.page_name}" (ID: ${data.page_id})! Ya puedes publicar automáticamente.`;
          loadFacebookConfig();
        } else {
          box.style.background = "rgba(239,68,68,0.16)";
          box.style.color = "#fca5a5";
          box.textContent = `❌ Error de conexión: ${data.error || "Token o Page ID inválido."}`;
        }
      }
    } catch (e) {
      if (box) {
        box.style.background = "rgba(239,68,68,0.16)";
        box.style.color = "#fca5a5";
        box.textContent = `❌ Error: ${e.message}`;
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function loadTaxonomy() {
    try {
      const res = await fetch("/api/marketplace/categories");
      if (!res.ok) return;
      const data = await res.json();
      admState.taxonomy = data;
      const veh = (data.categories || []).find((c) => c.slug === "Vehículos");
      if (veh) populateSelect("admVehSubcat", veh.subcategories || []);
      const opts = data.vehicle_options || {};
      populateSelect("admVehMarca", opts.brands || []);
      populateSelect("admVehTrans", opts.transmissions || []);
      populateSelect("admVehComb", opts.fuels || []);
      populateSelect("admVehEstado", opts.conditions || []);
    } catch (e) {}
  }

  async function loadAdminListings() {
    const container = document.getElementById("mktAdminListingsContainer");
    const badge = document.getElementById("mktPendingBadge");
    if (!container) return;

    try {
      // Conteo de pendientes para badge
      const pendRes = await fetch("/api/admin/marketplace/listings?estado_moderacion=Pendiente&categoria=Veh%C3%ADculos");
      if (pendRes.ok) {
        const pendList = await pendRes.json();
        if (badge) badge.textContent = String(pendList.length);
      }

      const url = `/api/admin/marketplace/listings?estado_moderacion=${encodeURIComponent(admState.modFilter)}&categoria=Veh%C3%ADculos`;
      const res = await fetch(url);
      if (res.status === 401) {
        container.innerHTML = `<p style="color:#94a3b8;font-size:0.86rem;">Inicia sesión como administrador para moderar vehículos.</p>`;
        return;
      }
      if (!res.ok) throw new Error("Error cargando vehículos");

      const items = await res.json();
      admState.listingsMap = {};
      items.forEach((it) => { admState.listingsMap[it.id] = it; });
      if (!items.length) {
        container.innerHTML = `<div style="padding:1.5rem;text-align:center;color:#94a3b8;border:1px dashed rgba(148,163,184,0.25);border-radius:10px;">No hay vehículos en estado <strong>${esc(admState.modFilter)}</strong>.</div>`;
        return;
      }

      container.innerHTML = items
        .map((it) => {
          const attrs = it.atributos || {};
          const sym = (it.moneda_origen || "USD").toUpperCase() === "USD" ? "US$" : "S/";
          const precio = `${sym} ${Math.round(Number(it.precio_venta) || 0).toLocaleString("en-US")}`;
          const img = it.foto_url || (it.galeria_fotos && it.galeria_fotos[0]) || "";
          const statusColor =
            it.estado_moderacion === "Aprobado"
              ? "#10b981"
              : it.estado_moderacion === "Rechazado"
              ? "#ef4444"
              : "#f59e0b";

          return `
          <div style="display:flex;gap:0.9rem;padding:0.85rem;border:1px solid var(--color-rule);border-radius:12px;background:var(--color-paper);flex-wrap:wrap;">
            ${
              img
                ? `<img src="${esc(img)}" alt="${esc(it.nombre)}" style="width:110px;height:84px;object-fit:cover;border-radius:8px;">`
                : `<div style="width:110px;height:84px;border-radius:8px;background:var(--color-surface);border:1px solid var(--color-rule);display:flex;align-items:center;justify-content:center;font-size:0.75rem;color:var(--color-muted);">Sin foto</div>`
            }
            <div style="flex:1;min-width:220px;">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
                <strong style="font-size:0.98rem;color:var(--color-ink);">${esc(it.nombre)}</strong>
                <span style="font-size:0.74rem;font-weight:600;padding:2px 9px;border-radius:999px;background:var(--color-surface);color:var(--color-ink);border:1px solid var(--color-rule-strong);">
                  ${esc(it.estado_moderacion)}
                </span>
              </div>
              <div style="font-size:0.92rem;font-weight:700;color:var(--color-accent-deep);font-family:var(--font-outlier);font-variant-numeric:tabular-nums;margin:3px 0;">${precio} <span style="color:var(--color-muted);font-family:var(--font-body);font-weight:400;font-size:0.8rem;">(${esc(it.ubicacion || "Perú")})</span></div>
              <div style="font-size:0.78rem;color:var(--color-ink-2);margin-bottom:6px;">
                ${attrs.kilometraje != null ? `${Number(attrs.kilometraje).toLocaleString("es-PE")} km, ` : ""}${esc(attrs.transmision || "")}, ${esc(attrs.combustible || "")}, vendedor: ${esc(it.vendedor_nombre || "KipuStock")} (${esc(it.vendedor_telefono || "-")})
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                <button type="button" class="btn btn-secondary btn-sm" data-edit-id="${it.id}">Editar</button>
                ${
                  it.estado_moderacion !== "Aprobado"
                    ? `<button type="button" class="btn btn-success btn-sm" data-approve-id="${it.id}">Aprobar</button>`
                    : ""
                }
                ${
                  it.estado_moderacion !== "Rechazado"
                    ? `<button type="button" class="btn btn-danger btn-sm" data-reject-id="${it.id}">Rechazar</button>`
                    : ""
                }
                <button type="button" class="btn btn-primary btn-sm" data-fb-publish-id="${it.id}">Publicar en FB</button>
                <button type="button" class="btn btn-secondary btn-sm" data-fb-mkt-id="${it.id}">${attrs.publicado_en_marketplace ? "En Marketplace" : "Marketplace"}</button>
                ${
                  attrs.facebook_post_url
                    ? `<a href="${esc(attrs.facebook_post_url)}" target="_blank" rel="noopener noreferrer" class="btn btn-success btn-sm">Ver en FB</a>`
                    : ""
                }
                <button type="button" class="btn btn-secondary btn-sm" data-fb-post-id="${it.id}">Copiar texto</button>
                <button type="button" class="btn btn-secondary btn-sm" data-share-url="${esc(it.share_url || "")}">Link OG</button>
                <button type="button" class="btn btn-danger btn-sm" data-delete-id="${it.id}" title="Eliminar anuncio">Eliminar</button>
              </div>
            </div>
          </div>`;
        })
        .join("");

      container.querySelectorAll("[data-approve-id]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.approveId;
          const r = await fetch(`/api/admin/marketplace/listings/${id}/approve`, { method: "POST" });
          if (r.ok) {
            const d = await r.json();
            await loadAdminListings();
            if (confirm("✅ Vehículo aprobado y publicado en /tienda.\n¿Deseas copiar el post listo para pegarlo en tu página de Facebook KIPUSTOCK?")) {
              copyText(d.facebook_post_text, "Post para Facebook KIPUSTOCK");
            }
          }
        });
      });

      container.querySelectorAll("[data-reject-id]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.rejectId;
          const motivo = prompt("Motivo del rechazo (opcional):") || "";
          const r = await fetch(`/api/admin/marketplace/listings/${id}/reject`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ motivo }),
          });
          if (r.ok) loadAdminListings();
        });
      });

      container.querySelectorAll("[data-fb-publish-id]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.fbPublishId;
          const prevText = btn.textContent;
          btn.disabled = true;
          btn.textContent = "⏳ Publicando...";
          try {
            const r = await fetch(`/api/admin/marketplace/listings/${id}/publish-facebook`, { method: "POST" });
            const d = await r.json();
            if (!r.ok) throw new Error(d.detail || "No se pudo publicar en Facebook");
            alert(`✅ ¡Publicado automáticamente en tu página de Facebook KIPUSTOCK!\nFotos subidas: ${d.photos_uploaded || 0}\nEnlace: ${d.post_url}`);
            loadAdminListings();
          } catch (err) {
            alert(`❌ ${err.message}`);
          } finally {
            btn.disabled = false;
            btn.textContent = prevText;
          }
        });
      });

      container.querySelectorAll("[data-fb-mkt-id]").forEach((btn) => {
        btn.addEventListener("click", () => openFacebookMarketplaceKit(Number(btn.dataset.fbMktId)));
      });

      container.querySelectorAll("[data-fb-post-id]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.fbPostId;
          const r = await fetch(`/api/admin/marketplace/listings/${id}/facebook-post`);
          if (r.ok) {
            const d = await r.json();
            copyText(d.facebook_post_text, "Post para Facebook KIPUSTOCK");
          }
        });
      });

      container.querySelectorAll("[data-edit-id]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const item = admState.listingsMap[Number(btn.dataset.editId)];
          if (item) startEditVehicle(item);
        });
      });

      container.querySelectorAll("[data-delete-id]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.deleteId;
          if (!confirm("¿Seguro que deseas eliminar este vehículo permanentemente?")) return;
          const r = await fetch(`/api/admin/marketplace/listings/${id}`, { method: "DELETE" });
          if (r.ok) {
            if (Number(admState.editingId) === Number(id)) cancelEditVehicle();
            loadAdminListings();
          }
        });
      });

      container.querySelectorAll("[data-share-url]").forEach((btn) => {
        btn.addEventListener("click", () => {
          copyText(btn.dataset.shareUrl, "Enlace Open Graph para Facebook");
        });
      });
    } catch (e) {
      container.innerHTML = `<p style="color:#f87171;">Error: ${esc(e.message)}</p>`;
    }
  }

  const MAX_ADM_PHOTOS = 15;

  function renderAdminPhotosPreview() {
    const statusEl = document.getElementById("admVehPhotosStatus");
    const previewEl = document.getElementById("admVehPhotosPreview");
    if (statusEl) {
      statusEl.textContent = admState.uploadedPhotos.length
        ? `✅ ${admState.uploadedPhotos.length} de ${MAX_ADM_PHOTOS} fotos listas`
        : `Haz clic o arrastra hasta ${MAX_ADM_PHOTOS} fotos. Puedes agregar en varios grupos.`;
    }
    if (!previewEl) return;
    previewEl.innerHTML = admState.uploadedPhotos
      .map(
        (url, idx) => `
      <div style="position:relative;width:66px;height:52px;border-radius:6px;overflow:hidden;border:1px solid rgba(148,163,184,0.35);">
        <img src="${esc(url)}" alt="Foto ${idx + 1}" style="width:100%;height:100%;object-fit:cover;">
        <button type="button" data-adm-rm="${idx}" style="position:absolute;top:1px;right:1px;width:17px;height:17px;border-radius:50%;border:none;background:rgba(239,68,68,0.9);color:#fff;font-size:11px;cursor:pointer;line-height:1;">&times;</button>
      </div>`
      )
      .join("");
    previewEl.querySelectorAll("[data-adm-rm]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        admState.uploadedPhotos.splice(Number(btn.dataset.admRm), 1);
        renderAdminPhotosPreview();
      });
    });
  }

  async function handleAdminPhotosUpload(files) {
    const statusEl = document.getElementById("admVehPhotosStatus");
    if (!files || !files.length) return;
    const remaining = Math.max(0, MAX_ADM_PHOTOS - admState.uploadedPhotos.length);
    if (remaining === 0) {
      if (statusEl) statusEl.textContent = `⚠️ Máximo ${MAX_ADM_PHOTOS} fotos alcanzado.`;
      return;
    }
    const list = Array.from(files).slice(0, remaining);
    for (let i = 0; i < list.length; i++) {
      if (statusEl) statusEl.textContent = `⏳ Subiendo foto ${i + 1} de ${list.length}...`;
      const fd = new FormData();
      fd.append("file", list[i]);
      try {
        const res = await fetch("/api/marketplace/upload-photo", { method: "POST", body: fd });
        if (res.ok) {
          const d = await res.json();
          if (d.url) {
            admState.uploadedPhotos.push(d.url);
            renderAdminPhotosPreview();
          }
        }
      } catch (e) {}
    }
    const inp = document.getElementById("admVehPhotos");
    if (inp) inp.value = "";
    renderAdminPhotosPreview();
  }

  function startEditVehicle(item) {
    const attrs = item.atributos || {};
    admState.editingId = item.id;
    document.getElementById("admVehEditId").value = String(item.id);
    document.getElementById("admVehFormTitle").textContent = `✏️ Editando: ${item.nombre}`;
    document.getElementById("admVehFormSub").textContent = "Modifica cualquier dato, moneda, precio o fotos y guarda los cambios.";
    document.getElementById("btnCancelEditVeh").style.display = "inline-flex";
    document.getElementById("btnAdmPublishVeh").textContent = "💾 Guardar Cambios del Auto";

    const setVal = (id, val) => {
      const el = document.getElementById(id);
      if (el && val !== undefined && val !== null) el.value = String(val);
    };
    const setChk = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.checked = Boolean(val);
    };

    setVal("admVehMarca", attrs.marca || "Toyota");
    setVal("admVehModelo", attrs.modelo_vehiculo || item.modelo || "");
    setVal("admVehAnio", attrs.anio || 2023);
    setVal("admVehVersion", attrs.version || "");
    setVal("admVehSubcat", item.subcategoria || attrs.carroceria || "Sedanes");
    setVal("admVehEstado", attrs.estado_vehiculo || "Usado - Bueno");
    setVal("admVehMoneda", (item.moneda_origen || "USD").toUpperCase());
    setVal("admVehPrecio", item.precio_venta || "");
    setVal("admVehPrecioAnt", item.precio_oferta || "");
    setVal("admVehKm", attrs.kilometraje != null ? attrs.kilometraje : 0);
    setVal("admVehTrans", attrs.transmision || "Automática");
    setVal("admVehComb", attrs.combustible || "Gasolina");
    setVal("admVehColor", attrs.color || "");
    setVal("admVehMotor", attrs.motor || "");
    setVal("admVehUbicacion", item.ubicacion || "");
    setVal("admVehVendNombre", item.vendedor_nombre || "KIPUSTOCK");
    setVal("admVehVendTel", item.vendedor_telefono || "51944830586");
    setVal("admVehDesc", item.notas || "");

    setChk("admVehSoat", attrs.soat_vigente !== false);
    setChk("admVehRevTec", attrs.revision_tecnica !== false);
    setChk("admVehUnicoDueno", Boolean(attrs.unico_dueno));
    setChk("admVehNegociable", attrs.negociable !== false);

    admState.uploadedPhotos = Array.isArray(item.galeria_fotos) && item.galeria_fotos.length
      ? [...item.galeria_fotos]
      : item.foto_url
      ? [item.foto_url]
      : [];
    renderAdminPhotosPreview();

    const card = document.getElementById("admVehFormCard");
    if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function cancelEditVehicle() {
    admState.editingId = null;
    const editEl = document.getElementById("admVehEditId");
    if (editEl) editEl.value = "";
    document.getElementById("admVehFormTitle").textContent = "➕ Publicar Auto (Aprobación Inmediata)";
    document.getElementById("admVehFormSub").textContent = "Registra un vehículo directamente en el catálogo o haz clic en \"✏️ Editar\" en cualquier auto de la lista.";
    document.getElementById("btnCancelEditVeh").style.display = "none";
    document.getElementById("btnAdmPublishVeh").textContent = "🚗 Publicar Auto en KipuStock";
    document.getElementById("formAdminCreateVehicle").reset();
    admState.uploadedPhotos = [];
    renderAdminPhotosPreview();
  }

  async function handleAdminCreateVehicle(e) {
    e.preventDefault();
    const btn = document.getElementById("btnAdmPublishVeh");
    if (btn) btn.disabled = true;

    const cfgName = (document.getElementById("cfgFbPageName")?.value || "KIPUSTOCK").trim();
    const isEditing = Boolean(admState.editingId);
    const payload = {
      marca: document.getElementById("admVehMarca").value,
      modelo_vehiculo: document.getElementById("admVehModelo").value.trim(),
      anio: Number(document.getElementById("admVehAnio").value),
      version: document.getElementById("admVehVersion").value.trim() || null,
      subcategoria: document.getElementById("admVehSubcat").value,
      moneda: document.getElementById("admVehMoneda").value,
      precio: Number(document.getElementById("admVehPrecio").value),
      precio_anterior: document.getElementById("admVehPrecioAnt").value ? Number(document.getElementById("admVehPrecioAnt").value) : null,
      kilometraje: Number(document.getElementById("admVehKm").value || 0),
      transmision: document.getElementById("admVehTrans").value,
      combustible: document.getElementById("admVehComb").value,
      color: document.getElementById("admVehColor").value.trim() || null,
      motor: document.getElementById("admVehMotor").value.trim() || null,
      ubicacion: document.getElementById("admVehUbicacion").value.trim(),
      estado_vehiculo: document.getElementById("admVehEstado").value,
      soat_vigente: document.getElementById("admVehSoat").checked,
      revision_tecnica: document.getElementById("admVehRevTec").checked,
      unico_dueno: document.getElementById("admVehUnicoDueno").checked,
      negociable: document.getElementById("admVehNegociable").checked,
      descripcion: document.getElementById("admVehDesc").value.trim() || null,
      fotos: admState.uploadedPhotos,
      vendedor_nombre: document.getElementById("admVehVendNombre").value.trim() || cfgName,
      vendedor_telefono: document.getElementById("admVehVendTel").value.trim() || "51944830586",
      vendedor_tipo: "KipuStock",
    };

    try {
      const endpoint = isEditing
        ? `/api/admin/marketplace/vehicles/${admState.editingId}`
        : "/api/admin/marketplace/vehicles";
      const method = isEditing ? "PUT" : "POST";

      const res = await fetch(endpoint, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "No se pudo guardar el vehículo");

      const openMktAfter = Boolean(document.getElementById("admVehAlsoMarketplace")?.checked);
      cancelEditVehicle();
      if (!isEditing) {
        admState.modFilter = "Aprobado";
        document.querySelectorAll(".mkt-mod-filter").forEach((b) => b.classList.toggle("active", b.dataset.mod === "Aprobado"));
      }
      await loadAdminListings();

      if (openMktAfter && data.id) {
        openFacebookMarketplaceKit(data.id);
      } else if (isEditing) {
        alert("✅ ¡Cambios guardados y actualizados en la tienda!");
      } else if (data.facebook_auto_result && data.facebook_auto_result.ok) {
        alert(`🚗 ¡Auto publicado en KipuStock y automáticamente en tu página de Facebook!\nEnlace FB: ${data.facebook_auto_result.post_url}`);
      } else if (confirm("🚗 ¡Auto publicado en KipuStock!\n¿Copiar ahora el post listo para tu página de Facebook KIPUSTOCK?")) {
        copyText(data.facebook_post_text, "Post para Facebook KIPUSTOCK");
      }
    } catch (err) {
      alert(`Error: ${err.message}`);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  let activeMktKit = null;

  async function openFacebookMarketplaceKit(listingId) {
    const modal = document.getElementById("fbMarketplaceModal");
    if (!modal) return;
    try {
      const r = await fetch(`/api/admin/marketplace/listings/${listingId}/marketplace-kit`);
      if (!r.ok) throw new Error("No se pudo preparar el kit de Marketplace");
      const kit = await r.json();
      activeMktKit = kit;

      document.getElementById("fbMktModalTitle").textContent = `🛒 Facebook Marketplace: ${kit.nombre}`;
      const zipBtn = document.getElementById("fbMktDownloadZipBtn");
      if (zipBtn) {
        zipBtn.href = kit.photos_zip_url;
        zipBtn.textContent = `📦 2. Descargar ${kit.fotos_count || 0} Fotos (.ZIP)`;
        zipBtn.style.display = kit.fotos_count > 0 ? "inline-flex" : "none";
      }

      const f = kit.fields || {};
      const fieldPairs = [
        ["Tipo de vehículo", f.tipo_vehiculo],
        ["Año", f.anio],
        ["Marca", f.marca],
        ["Modelo", f.modelo],
        ["Precio", `${f.moneda === "USD" ? "US$" : "S/"} ${f.precio}`],
        ["Kilometraje", `${f.kilometraje} km`],
        ["Carrocería", f.carroceria],
        ["Transmisión", f.transmision],
        ["Combustible", f.combustible],
        ["Color", f.color || "-"],
        ["Estado", f.estado],
        ["Ubicación", f.ubicacion],
      ];

      const grid = document.getElementById("fbMktFieldsGrid");
      if (grid) {
        grid.innerHTML = fieldPairs
          .map(
            ([k, v]) => `
          <div style="background:var(--color-paper);border:1px solid var(--color-rule);border-radius:8px;padding:0.45rem 0.6rem;display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <div style="min-width:0;">
              <div style="font-size:0.68rem;color:var(--color-muted);">${esc(k)}</div>
              <div style="font-size:0.82rem;font-weight:600;color:var(--color-ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(v)}</div>
            </div>
            <button type="button" class="btn btn-secondary btn-xs" data-copy-val="${esc(v)}" title="Copiar">Copiar</button>
          </div>`
          )
          .join("");
        grid.querySelectorAll("[data-copy-val]").forEach((b) => {
          b.addEventListener("click", () => copyText(b.dataset.copyVal, "Valor"));
        });
      }

      document.getElementById("fbMktDescTextarea").value = kit.descripcion_marketplace || "";
      const stTxt = document.getElementById("fbMktStatusText");
      const toggleBtn = document.getElementById("btnToggleFbMktMarked");
      if (stTxt) {
        stTxt.textContent = kit.publicado_en_marketplace
          ? "Estado: ✅ Marcado como publicado en Marketplace"
          : "Estado: Pendiente en Marketplace";
        stTxt.style.color = kit.publicado_en_marketplace ? "#34d399" : "#94a3b8";
      }
      if (toggleBtn) {
        toggleBtn.textContent = kit.publicado_en_marketplace
          ? "↩️ Desmarcar de Marketplace"
          : "✅ Marcar como publicado en Marketplace";
      }

      modal.classList.remove("hidden");
    } catch (err) {
      alert(`Error: ${err.message}`);
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const closeMktBtn = document.getElementById("btnCloseFbMktModal");
    if (closeMktBtn) {
      closeMktBtn.addEventListener("click", () => {
        document.getElementById("fbMarketplaceModal")?.classList.add("hidden");
      });
    }
    const copyDescBtn = document.getElementById("btnCopyFbMktDesc");
    if (copyDescBtn) {
      copyDescBtn.addEventListener("click", () => {
        const txt = document.getElementById("fbMktDescTextarea")?.value || "";
        copyText(txt, "Descripción para Facebook Marketplace");
      });
    }
    const toggleMktBtn = document.getElementById("btnToggleFbMktMarked");
    if (toggleMktBtn) {
      toggleMktBtn.addEventListener("click", async () => {
        if (!activeMktKit) return;
        const nextVal = !activeMktKit.publicado_en_marketplace;
        const r = await fetch(`/api/admin/marketplace/listings/${activeMktKit.id}/mark-marketplace?published=${nextVal}`, {
          method: "POST",
        });
        if (r.ok) {
          await openFacebookMarketplaceKit(activeMktKit.id);
          loadAdminListings();
        }
      });
    }
    loadTaxonomy();
    loadFacebookConfig();

    const fbForm = document.getElementById("formFbPageConfig");
    if (fbForm) fbForm.addEventListener("submit", saveFacebookConfig);

    const testFbBtn = document.getElementById("btnTestFbConnection");
    if (testFbBtn) testFbBtn.addEventListener("click", testFacebookConnectionUI);

    const refreshBtn = document.getElementById("btnRefreshMktAdmin");
    if (refreshBtn) refreshBtn.addEventListener("click", loadAdminListings);

    document.querySelectorAll(".mkt-mod-filter").forEach((btn) => {
      btn.addEventListener("click", () => {
        admState.modFilter = btn.dataset.mod;
        document.querySelectorAll(".mkt-mod-filter").forEach((b) => b.classList.toggle("active", b === btn));
        loadAdminListings();
      });
    });

    const admPhotos = document.getElementById("admVehPhotos");
    const admDropzone = document.getElementById("admVehDropzone");
    const admPickBtn = document.getElementById("btnAdmPickPhotos");
    if (admPhotos) admPhotos.addEventListener("change", (e) => handleAdminPhotosUpload(e.target.files));
    if (admPickBtn && admPhotos) {
      admPickBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        admPhotos.click();
      });
    }
    if (admDropzone && admPhotos) {
      admDropzone.addEventListener("click", () => admPhotos.click());
      ["dragenter", "dragover"].forEach((ev) =>
        admDropzone.addEventListener(ev, (e) => {
          e.preventDefault();
          e.stopPropagation();
          admDropzone.style.borderColor = "#34d399";
        })
      );
      ["dragleave", "drop"].forEach((ev) =>
        admDropzone.addEventListener(ev, (e) => {
          e.preventDefault();
          e.stopPropagation();
          admDropzone.style.borderColor = "rgba(56,189,248,0.45)";
        })
      );
      admDropzone.addEventListener("drop", (e) => {
        const dtFiles = e.dataTransfer && e.dataTransfer.files;
        if (dtFiles && dtFiles.length) handleAdminPhotosUpload(dtFiles);
      });
    }

    const admForm = document.getElementById("formAdminCreateVehicle");
    if (admForm) admForm.addEventListener("submit", handleAdminCreateVehicle);

    const cancelEditBtn = document.getElementById("btnCancelEditVeh");
    if (cancelEditBtn) cancelEditBtn.addEventListener("click", cancelEditVehicle);

    const mktTabBtn = document.querySelector('.nav-tab[data-tab="tab-marketplace"]');
    if (mktTabBtn) {
      mktTabBtn.addEventListener("click", () => {
        loadFacebookConfig();
        loadAdminListings();
      });
    }

    // Importador rápido desde cualquier URL de Google/tienda
    const btnFetchUrl = document.getElementById("btnFetchExternalUrl");
    const urlInput = document.getElementById("importExternalUrlInput");
    const previewBox = document.getElementById("urlImportPreviewBox");

    async function handleImportExternalUrl() {
      const url = (urlInput?.value || "").trim();
      if (!url) {
        alert("Pega primero el enlace (URL) del artículo encontrado en Google.");
        return;
      }
      if (btnFetchUrl) {
        btnFetchUrl.disabled = true;
        btnFetchUrl.textContent = "⏳ Extrayendo...";
      }
      try {
        const r = await fetch("/api/import-from-url", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url }),
        });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || "No se pudo extraer el enlace");

        let currentFotoUrl = d.foto_url || "";
        const renderThumbHtml = (u) =>
          u
            ? `<img id="impUrlThumbImg" src="${esc(u)}" referrerpolicy="no-referrer" alt="${esc(d.nombre)}" style="width:92px;height:92px;object-fit:cover;border-radius:10px;border:1px solid var(--color-rule);">`
            : `<div id="impUrlThumbImg" style="width:92px;height:92px;border-radius:10px;background:var(--color-paper);border:1px solid var(--color-rule);display:flex;align-items:center;justify-content:center;font-size:0.75rem;color:var(--color-muted);">Sin foto</div>`;

        previewBox.innerHTML = `
          ${d.warning ? `<div style="font-size:0.78rem;color:var(--color-warning-ink);margin-bottom:8px;">${esc(d.warning)}</div>` : ""}
          <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:flex-start;">
            <div style="display:flex;flex-direction:column;align-items:center;gap:5px;">
              <div id="impUrlThumbWrap">${renderThumbHtml(currentFotoUrl)}</div>
              <input type="file" id="impUrlCustomPhotoInput" accept="image/*" style="display:none;">
              <button type="button" class="btn btn-secondary btn-xs" id="btnImpChangePhoto">Cambiar foto</button>
            </div>
            <div style="flex:1;min-width:220px;display:grid;grid-template-columns:1fr 1fr;gap:8px;">
              <div style="grid-column:1 / -1;">
                <label style="font-size:0.72rem;color:var(--color-ink-2);">Nombre del producto</label>
                <input type="text" id="impUrlNombre" class="form-control form-control-sm" value="${esc(d.nombre)}">
              </div>
              <div>
                <label style="font-size:0.72rem;color:var(--color-ink-2);">Costo compra (${esc(d.moneda)})</label>
                <input type="number" id="impUrlCosto" class="form-control form-control-sm" step="0.01" min="0" value="${Number(d.precio_compra || 0)}">
              </div>
              <div>
                <label style="font-size:0.72rem;color:var(--color-ink-2);">Precio venta (${esc(d.moneda)})</label>
                <input type="number" id="impUrlVenta" class="form-control form-control-sm" step="0.01" min="0" value="${Number(d.precio_venta_sugerido || 0)}">
              </div>
              <div>
                <label style="font-size:0.72rem;color:var(--color-ink-2);">Tienda / Proveedor</label>
                <input type="text" id="impUrlTienda" class="form-control form-control-sm" value="${esc(d.tienda)}">
              </div>
              <div>
                <label style="font-size:0.72rem;color:var(--color-ink-2);">Tiempo de entrega</label>
                <input type="text" id="impUrlEntrega" class="form-control form-control-sm" value="${esc(d.tiempo_entrega_sugerido || "24 a 48 hrs")}">
              </div>
            </div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px;justify-content:flex-end;">
            <button type="button" class="btn btn-secondary btn-sm" id="btnCloseImpUrl">Cerrar</button>
            <button type="button" class="btn btn-primary btn-sm" id="btnImpToOnDemand">Publicar bajo pedido</button>
            <button type="button" class="btn btn-success btn-sm" id="btnImpToOwnStock">Pasar a mi stock</button>
          </div>
        `;
        previewBox.classList.remove("hidden");

        const customPhotoInp = document.getElementById("impUrlCustomPhotoInput");
        document.getElementById("btnImpChangePhoto")?.addEventListener("click", () => customPhotoInp?.click());
        customPhotoInp?.addEventListener("change", async (ev) => {
          const f = ev.target.files && ev.target.files[0];
          if (!f) return;
          const fd = new FormData();
          fd.append("file", f);
          const up = await fetch("/api/marketplace/upload-photo", { method: "POST", body: fd });
          if (up.ok) {
            const upData = await up.json();
            if (upData.url) {
              currentFotoUrl = upData.url;
              const wrap = document.getElementById("impUrlThumbWrap");
              if (wrap) wrap.innerHTML = renderThumbHtml(currentFotoUrl);
            }
          }
        });

        document.getElementById("btnCloseImpUrl")?.addEventListener("click", () => {
          previewBox.classList.add("hidden");
        });

        document.getElementById("btnImpToOnDemand")?.addEventListener("click", async (ev) => {
          const b = ev.currentTarget;
          b.disabled = true;
          b.textContent = "⏳ Publicando...";
          try {
            const resp = await fetch("/api/store/publish-on-demand", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                nombre: document.getElementById("impUrlNombre").value.trim(),
                tienda: document.getElementById("impUrlTienda").value.trim() || d.tienda,
                precio_compra: Number(document.getElementById("impUrlCosto").value || 0),
                precio_venta: Number(document.getElementById("impUrlVenta").value || 0),
                foto_url: currentFotoUrl || null,
                url_compra: d.url_compra,
                tiempo_entrega: document.getElementById("impUrlEntrega").value.trim() || "24 a 48 hrs",
                notas: d.descripcion || `Importado desde ${d.url_compra}`,
                agregar_a_lote: true,
              }),
            });
            const pubData = await resp.json();
            if (!resp.ok) throw new Error(pubData.detail || "Error al publicar");
            alert(`✅ ¡Publicado Bajo Pedido en tu tienda con código ${pubData.sku}!`);
            previewBox.classList.add("hidden");
            if (urlInput) urlInput.value = "";
          } catch (err) {
            alert(`❌ ${err.message}`);
            b.disabled = false;
            b.textContent = "🏪 Publicar en Mostrador (Bajo Pedido)";
          }
        });

        document.getElementById("btnImpToOwnStock")?.addEventListener("click", () => {
          const invTab = document.querySelector('.nav-tab[data-tab="tab-inventory"]');
          if (invTab) invTab.click();
          const setV = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
          setV("prodName", document.getElementById("impUrlNombre").value.trim());
          setV("prodModel", `Prov. ${document.getElementById("impUrlTienda").value.trim()}`);
          setV("prodCost", Number(document.getElementById("impUrlCosto").value || 0).toFixed(2));
          setV("prodPrice", Number(document.getElementById("impUrlVenta").value || 0).toFixed(2));
          setV("prodNotes", `Importado desde enlace: ${d.url_compra}\n${d.descripcion || ""}`.trim());
          const hiddenFoto = document.getElementById("prodPhotoUrl");
          if (hiddenFoto && currentFotoUrl) hiddenFoto.value = currentFotoUrl;
          const prevImg = document.getElementById("prodPhotoPreview");
          const prevWrap = document.getElementById("prodPhotoPreviewWrap");
          if (prevImg && currentFotoUrl) {
            prevImg.src = currentFotoUrl;
            if (prevWrap) prevWrap.classList.remove("hidden");
          }
          previewBox.classList.add("hidden");
          if (urlInput) urlInput.value = "";
          alert("📦 Datos cargados en Mercadería Propia. Solo indica tu stock y haz clic en Guardar.");
        });
      } catch (err) {
        alert(`❌ ${err.message}`);
      } finally {
        if (btnFetchUrl) {
          btnFetchUrl.disabled = false;
          btnFetchUrl.textContent = "🔍 Extraer Producto";
        }
      }
    }

    if (btnFetchUrl) btnFetchUrl.addEventListener("click", handleImportExternalUrl);
    if (urlInput) {
      urlInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          handleImportExternalUrl();
        }
      });
    }
  });
})();
