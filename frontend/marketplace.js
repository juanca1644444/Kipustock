/**
 * KIPUSTOCK MARKETPLACE - Categorías, Módulo Autos y Conexión Facebook KIPUSTOCK
 */
(() => {
  const EXCHANGE_RATE = 3.75;
  const CAR_PLACEHOLDER =
    "data:image/svg+xml;charset=UTF-8,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20width%3D%22480%22%20height%3D%22320%22%20viewBox%3D%220%200%2024%2024%22%20fill%3D%22none%22%20stroke%3D%22%2364748b%22%20stroke-width%3D%221.4%22%3E%3Crect%20width%3D%2224%22%20height%3D%2224%22%20fill%3D%22%230f172a%22%2F%3E%3Cpath%20d%3D%22M5%2017h14M6%2017l1.5-5h9l1.5%205M7.5%2012L9%208h6l1.5%204%22%2F%3E%3Ccircle%20cx%3D%228%22%20cy%3D%2217%22%20r%3D%221.5%22%2F%3E%3Ccircle%20cx%3D%2216%22%20cy%3D%2217%22%20r%3D%221.5%22%2F%3E%3C%2Fsvg%3E";

  const mktState = {
    taxonomy: null,
    activeCategory: "all",
    activeSubcategory: "all",
    vehicleFilters: {
      marca: "",
      anioMin: "",
      anioMax: "",
      precioMin: "",
      precioMax: "",
      transmision: "",
      combustible: "",
      ubicacion: "",
      sort: "recientes",
    },
    favorites: new Set(JSON.parse(localStorage.getItem("kipustock_favs") || "[]")),
    uploadedPhotos: [],
    detailPhotos: [],
    detailPhotoIdx: 0,
    currentDetailItem: null,
  };

  function getStoreConfig() {
    if (window.KipuStore && window.KipuStore.getState) {
      return window.KipuStore.getState().config || {};
    }
    return {};
  }

  function formatVehiclePrice(amount, monedaOrigen, displayCurrency) {
    const val = Number(amount) || 0;
    const orig = (monedaOrigen || "USD").toUpperCase();
    // Si el anuncio es en USD, mostrar en USD por defecto (o convertido si el usuario alterna)
    if (orig === "USD") {
      if (displayCurrency === "PEN") {
        return `S/ ${Math.round(val * EXCHANGE_RATE).toLocaleString("es-PE")}`;
      }
      return `US$ ${Math.round(val).toLocaleString("en-US")}`;
    }
    if (displayCurrency === "USD") {
      return `US$ ${Math.round(val / EXCHANGE_RATE).toLocaleString("en-US")}`;
    }
    return `S/ ${Math.round(val).toLocaleString("es-PE")}`;
  }

  function isRecentlyListed(fechaIso) {
    if (!fechaIso) return false;
    const diffMs = Date.now() - new Date(fechaIso).getTime();
    return diffMs >= 0 && diffMs <= 48 * 3600 * 1000;
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function buildVehicleCard(item, displayCurrency) {
    const card = document.createElement("article");
    card.className = "product-card vehicle-card";
    const attrs = item.atributos || {};
    const imgSrc = item.foto_url || (item.galeria_fotos && item.galeria_fotos[0]) || CAR_PLACEHOLDER;
    const origCurr = item.moneda_origen || "USD";
    // Para autos, respetar USD como moneda principal cuando la moneda de origen es USD
    const priceMain = origCurr === "USD"
      ? `US$ ${Math.round(Number(item.precio_venta) || 0).toLocaleString("en-US")}`
      : formatVehiclePrice(item.precio_venta, origCurr, displayCurrency);

    const oldPriceHtml =
      item.precio_oferta && Number(item.precio_oferta) > Number(item.precio_venta)
        ? `<span class="price-old" style="text-decoration:line-through;color:#94a3b8;font-size:0.82rem;margin-right:6px;">${
            origCurr === "USD"
              ? `US$ ${Math.round(Number(item.precio_oferta)).toLocaleString("en-US")}`
              : formatVehiclePrice(item.precio_oferta, origCurr, displayCurrency)
          }</span>`
        : "";

    const badgeText = isRecentlyListed(item.fecha_creacion)
      ? "✨ Recién publicado"
      : `🚗 ${item.subcategoria || attrs.carroceria || "Vehículo"}`;

    const kmText = attrs.kilometraje != null ? `${Number(attrs.kilometraje).toLocaleString("es-PE")} km` : null;
    const pills = [
      attrs.anio ? `📅 ${attrs.anio}` : null,
      kmText ? `🛣️ ${kmText}` : null,
      attrs.transmision ? `⚙️ ${attrs.transmision}` : null,
      attrs.combustible ? `⛽ ${attrs.combustible}` : null,
    ].filter(Boolean);

    const cfg = getStoreConfig();
    const waPhone = (item.vendedor_telefono || cfg.whatsapp_ventas || "51944830586").replace(/[^0-9]/g, "");
    const shareUrl = `${window.location.origin}/anuncio/${item.id}`;
    const waMsg = `Hola, vi el vehículo *${item.nombre}* (${priceMain}) en KipuStock Marketplace.\nEnlace: ${shareUrl}\n¿Sigue disponible?`;
    const waUrl = `https://wa.me/${waPhone}?text=${encodeURIComponent(waMsg)}`;
    const totalFotos = Array.isArray(item.galeria_fotos) && item.galeria_fotos.length
      ? item.galeria_fotos.length
      : (item.foto_url ? 1 : 0);

    card.innerHTML = `
      <div class="product-img-box">
        <span class="badge-estado-card badge-nuevo">${escapeHtml(badgeText)}</span>
        ${totalFotos > 1 ? `<span class="veh-photo-count-pill">📸 ${totalFotos}</span>` : ""}
        <img class="product-img" src="${escapeHtml(imgSrc)}" alt="${escapeHtml(item.nombre)}" loading="lazy" onerror="this.onerror=null;this.src='${CAR_PLACEHOLDER}'">
      </div>
      <div class="product-info-box">
        <div class="product-price-row" style="align-items:baseline;flex-wrap:wrap;gap:5px;">
          <span class="price-num" style="color:#34d399;font-size:1.08rem;">${priceMain}</span>
          ${oldPriceHtml}
        </div>
        <h3 class="product-title" title="${escapeHtml(item.nombre)}">${escapeHtml(item.nombre)}</h3>
        <div class="veh-loc-row">📍 ${escapeHtml(item.ubicacion || "Perú")}${kmText ? ` · ${escapeHtml(kmText)}` : ""}${attrs.transmision ? ` · ${escapeHtml(attrs.transmision)}` : ""}</div>
        <div class="product-actions-row">
          <button type="button" class="btn-veh-detail" data-detail-id="${item.id}">Ver Fotos y Ficha</button>
          <a href="${waUrl}" target="_blank" rel="noopener noreferrer" class="btn-quick-wa" title="Contactar por WhatsApp" onclick="event.stopPropagation()">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M.057 24l1.687-6.163c-1.041-1.804-1.588-3.849-1.587-5.946.003-6.556 5.338-11.891 11.893-11.891 3.181.001 6.167 1.24 8.413 3.488 2.245 2.248 3.481 5.236 3.48 8.414-.003 6.557-5.338 11.892-11.893 11.892-1.99-.001-3.951-.5-5.688-1.448l-6.305 1.654zm6.597-3.807c1.676.995 3.276 1.591 5.392 1.592 5.448 0 9.886-4.434 9.889-9.885.002-5.462-4.415-9.89-9.881-9.892-5.452 0-9.887 4.434-9.889 9.884-.001 2.225.651 3.891 1.746 5.634l-.999 3.648 3.742-.981z"/></svg>
          </a>
        </div>
      </div>
    `;

    card.addEventListener("click", () => openVehicleDetail(item));
    return card;
  }

  function renderActiveCategory(allProducts, displayCurrency, searchQuery) {
    const grid = document.getElementById("productsGrid");
    const countEl = document.getElementById("catalogCountText");
    if (!grid) return;

    const vf = mktState.vehicleFilters;
    const q = (searchQuery || "").toLowerCase().trim();

    let items = (allProducts || []).filter((p) => (p.categoria || "General") === "Vehículos");

    if (mktState.activeSubcategory && mktState.activeSubcategory !== "all") {
      items = items.filter((p) => (p.subcategoria || "").toLowerCase() === mktState.activeSubcategory.toLowerCase());
    }
    if (q) {
      items = items.filter((p) =>
        `${p.nombre || ""} ${p.modelo || ""} ${p.ubicacion || ""} ${p.notas || ""} ${JSON.stringify(p.atributos || {})}`
          .toLowerCase()
          .includes(q)
      );
    }
    if (vf.marca) {
      items = items.filter((p) => String((p.atributos || {}).marca || "").toLowerCase() === vf.marca.toLowerCase());
    }
    if (vf.anioMin) {
      items = items.filter((p) => Number((p.atributos || {}).anio || 0) >= Number(vf.anioMin));
    }
    if (vf.anioMax) {
      items = items.filter((p) => Number((p.atributos || {}).anio || 9999) <= Number(vf.anioMax));
    }
    if (vf.precioMin) {
      items = items.filter((p) => Number(p.precio_venta || 0) >= Number(vf.precioMin));
    }
    if (vf.precioMax) {
      items = items.filter((p) => Number(p.precio_venta || 0) <= Number(vf.precioMax));
    }
    if (vf.transmision) {
      items = items.filter((p) => String((p.atributos || {}).transmision || "").toLowerCase() === vf.transmision.toLowerCase());
    }
    if (vf.combustible) {
      items = items.filter((p) => String((p.atributos || {}).combustible || "").toLowerCase() === vf.combustible.toLowerCase());
    }
    if (vf.ubicacion) {
      const u = vf.ubicacion.toLowerCase().trim();
      items = items.filter((p) => (p.ubicacion || "").toLowerCase().includes(u));
    }

    if (vf.sort === "precio_asc") {
      items.sort((a, b) => (a.precio_venta || 0) - (b.precio_venta || 0));
    } else if (vf.sort === "precio_desc") {
      items.sort((a, b) => (b.precio_venta || 0) - (a.precio_venta || 0));
    } else {
      items.sort((a, b) => new Date(b.fecha_creacion || 0) - new Date(a.fecha_creacion || 0));
    }

    if (countEl) {
      countEl.textContent = `Mostrando ${items.length} vehículo${items.length === 1 ? "" : "s"} disponible${items.length === 1 ? "" : "s"}`;
    }

    grid.innerHTML = "";
    if (items.length === 0) {
      grid.innerHTML = `
        <div style="grid-column: 1 / -1; padding: 3rem 1.5rem; text-align: center; color: #94a3b8; background: rgba(15,23,42,0.7); border: 1px dashed rgba(56,189,248,0.35); border-radius: 16px;">
          <div style="font-size: 2.6rem; margin-bottom: 0.5rem;">🚗</div>
          <h4 style="color: #ffffff; margin: 0 0 0.35rem;">Aún no hay autos con esos filtros</h4>
          <p style="font-size: 0.88rem; margin-bottom: 1rem;">Prueba limpiar los filtros o sé el primero en publicar tu auto en KipuStock.</p>
          <button type="button" class="btn-sell-vehicle" id="btnEmptySellVehicle">+ Publicar mi Auto Ahora</button>
        </div>
      `;
      const btnEmpty = document.getElementById("btnEmptySellVehicle");
      if (btnEmpty) btnEmpty.addEventListener("click", openSellModal);
      return;
    }

    items.forEach((item) => grid.appendChild(buildVehicleCard(item, displayCurrency)));
  }

  function updateDetailPhoto() {
    const mainImg = document.getElementById("vdMainPhoto");
    const counter = document.getElementById("vdPhotoCounter");
    const thumbsRow = document.getElementById("vdThumbsRow");
    const photos = mktState.detailPhotos.length ? mktState.detailPhotos : [CAR_PLACEHOLDER];
    const idx = Math.max(0, Math.min(mktState.detailPhotoIdx, photos.length - 1));
    mktState.detailPhotoIdx = idx;

    if (mainImg) mainImg.src = photos[idx];
    if (counter) counter.textContent = `${idx + 1} / ${photos.length}`;
    if (thumbsRow) {
      thumbsRow.querySelectorAll(".mkt-thumb").forEach((img, i) => {
        img.classList.toggle("active", i === idx);
      });
    }
  }

  function openVehicleDetail(item) {
    const modal = document.getElementById("vehicleDetailModal");
    if (!modal) return;
    mktState.currentDetailItem = item;

    const attrs = item.atributos || {};
    const photos = Array.isArray(item.galeria_fotos) && item.galeria_fotos.length
      ? item.galeria_fotos
      : item.foto_url
      ? [item.foto_url]
      : [CAR_PLACEHOLDER];
    mktState.detailPhotos = photos;
    mktState.detailPhotoIdx = 0;

    const thumbsRow = document.getElementById("vdThumbsRow");
    if (thumbsRow) {
      thumbsRow.innerHTML = photos
        .map((url, idx) => `<img class="mkt-thumb ${idx === 0 ? "active" : ""}" src="${escapeHtml(url)}" data-idx="${idx}" alt="Foto ${idx + 1}">`)
        .join("");
      thumbsRow.querySelectorAll(".mkt-thumb").forEach((img) => {
        img.addEventListener("click", () => {
          mktState.detailPhotoIdx = Number(img.dataset.idx);
          updateDetailPhoto();
        });
      });
    }
    updateDetailPhoto();

    const badges = [];
    if (item.subcategoria) badges.push(`<span class="vd-badge">🚗 ${escapeHtml(item.subcategoria)}</span>`);
    if (attrs.estado_vehiculo) badges.push(`<span class="vd-badge">${escapeHtml(attrs.estado_vehiculo)}</span>`);
    if (attrs.soat_vigente) badges.push(`<span class="vd-badge green">✅ SOAT vigente</span>`);
    if (attrs.revision_tecnica) badges.push(`<span class="vd-badge green">✅ Rev. Técnica</span>`);
    if (attrs.unico_dueno) badges.push(`<span class="vd-badge green">⭐ Único dueño</span>`);
    document.getElementById("vdBadges").innerHTML = badges.join("");

    document.getElementById("vdTitle").textContent = item.nombre;

    const origCurr = (item.moneda_origen || "USD").toUpperCase();
    const sym = origCurr === "USD" ? "US$" : "S/";
    const mainPrice = `${sym} ${Math.round(Number(item.precio_venta) || 0).toLocaleString("en-US")}`;
    const altPrice =
      origCurr === "USD"
        ? `≈ S/ ${Math.round((Number(item.precio_venta) || 0) * EXCHANGE_RATE).toLocaleString("es-PE")}`
        : `≈ US$ ${Math.round((Number(item.precio_venta) || 0) / EXCHANGE_RATE).toLocaleString("en-US")}`;

    document.getElementById("vdPriceBlock").innerHTML = `
      ${mainPrice}
      <span style="font-size:0.85rem;color:#94a3b8;font-weight:500;margin-left:8px;">(${altPrice})${attrs.negociable ? " · Negociable" : ""}</span>
    `;
    document.getElementById("vdMetaLoc").textContent = `📍 ${item.ubicacion || "Perú"} · Código ${item.sku || "#" + item.id}`;

    const cfg = getStoreConfig();
    const waPhone = (item.vendedor_telefono || cfg.whatsapp_ventas || "51944830586").replace(/[^0-9]/g, "");
    const shareUrl = `${window.location.origin}/anuncio/${item.id}`;
    const waMsg = `Hola, estoy interesado en el vehículo *${item.nombre}* (${mainPrice}) publicado en KipuStock.\nVer anuncio: ${shareUrl}`;
    document.getElementById("vdBtnWa").href = `https://wa.me/${waPhone}?text=${encodeURIComponent(waMsg)}`;
    document.getElementById("vdBtnFb").href = cfg.facebook_messenger_url || cfg.facebook_page_url || "https://m.me/61596778756883";

    const specs = [
      ["Marca", attrs.marca],
      ["Modelo", attrs.modelo_vehiculo || item.modelo],
      ["Año", attrs.anio],
      ["Kilometraje", attrs.kilometraje != null ? `${Number(attrs.kilometraje).toLocaleString("es-PE")} km` : null],
      ["Transmisión", attrs.transmision],
      ["Combustible", attrs.combustible],
      ["Carrocería", item.subcategoria || attrs.carroceria],
      ["Color", attrs.color],
      ["Motor", attrs.motor],
      ["Estado", attrs.estado_vehiculo],
    ].filter(([, v]) => v !== null && v !== undefined && String(v).trim() !== "");

    document.getElementById("vdSpecsGrid").innerHTML = specs
      .map(([k, v]) => `<div class="vd-spec-item"><span>${escapeHtml(k)}</span><strong>${escapeHtml(v)}</strong></div>`)
      .join("");

    document.getElementById("vdDescription").textContent =
      item.notas || "Vehículo disponible para coordinación y revisión presencial previa cita.";

    document.getElementById("vdSellerBox").innerHTML = `
      <strong>Vendedor:</strong> ${escapeHtml(item.vendedor_nombre || "KipuStock Autos")} (${escapeHtml(attrs.vendedor_tipo || "Verificado")})
      ${item.vendedor_telefono ? ` · <strong>Tel:</strong> ${escapeHtml(item.vendedor_telefono)}` : ""}
    `;

    const saveBtn = document.getElementById("vdBtnSave");
    if (saveBtn) {
      const isFav = mktState.favorites.has(item.id);
      saveBtn.textContent = isFav ? "♥ Guardado" : "♡ Guardar";
    }

    modal.style.display = "flex";
  }

  function openSellModal() {
    const modal = document.getElementById("sellVehicleModal");
    if (modal) modal.style.display = "flex";
  }

  function closeSellModal() {
    const modal = document.getElementById("sellVehicleModal");
    if (modal) modal.style.display = "none";
  }

  const MAX_VEHICLE_PHOTOS = 15;

  function renderSellPhotosPreview() {
    const box = document.getElementById("sellPhotosPreview");
    const hint = document.getElementById("sellUploadHint");
    if (hint) {
      hint.textContent = mktState.uploadedPhotos.length
        ? `✅ ${mktState.uploadedPhotos.length} de ${MAX_VEHICLE_PHOTOS} fotos cargadas (haz clic en una foto para ponerla como Portada)`
        : `Haz clic o arrastra aquí hasta ${MAX_VEHICLE_PHOTOS} fotos de tu auto (exterior, interior, tablero, motor).`;
    }
    if (!box) return;
    box.innerHTML = mktState.uploadedPhotos
      .map(
        (url, idx) => `
      <div class="sell-photo-thumb" title="${idx === 0 ? "Foto de portada" : "Clic para poner como portada"}">
        <img src="${escapeHtml(url)}" alt="Foto ${idx + 1}" data-make-cover="${idx}" style="cursor:pointer;">
        <span class="sell-photo-badge ${idx === 0 ? "portada" : ""}">${idx === 0 ? "Portada" : `#${idx + 1}`}</span>
        <button type="button" data-remove-idx="${idx}" title="Quitar">&times;</button>
      </div>`
      )
      .join("");
    box.querySelectorAll("button[data-remove-idx]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        mktState.uploadedPhotos.splice(Number(btn.dataset.removeIdx), 1);
        renderSellPhotosPreview();
      });
    });
    box.querySelectorAll("img[data-make-cover]").forEach((img) => {
      img.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const idx = Number(img.dataset.makeCover);
        if (idx > 0 && idx < mktState.uploadedPhotos.length) {
          const [picked] = mktState.uploadedPhotos.splice(idx, 1);
          mktState.uploadedPhotos.unshift(picked);
          renderSellPhotosPreview();
        }
      });
    });
  }

  async function handleSellPhotosUpload(files) {
    const hint = document.getElementById("sellUploadHint");
    const errEl = document.getElementById("sellUploadError");
    if (errEl) {
      errEl.style.display = "none";
      errEl.textContent = "";
    }
    if (!files || !files.length) return;

    const remaining = Math.max(0, MAX_VEHICLE_PHOTOS - mktState.uploadedPhotos.length);
    if (remaining === 0) {
      if (errEl) {
        errEl.textContent = `Ya alcanzaste el máximo de ${MAX_VEHICLE_PHOTOS} fotos. Quita alguna si deseas reemplazarla.`;
        errEl.style.display = "block";
      }
      return;
    }

    const toUpload = Array.from(files).slice(0, remaining);
    const errors = [];

    for (let i = 0; i < toUpload.length; i++) {
      const file = toUpload[i];
      if (hint) hint.textContent = `⏳ Subiendo foto ${i + 1} de ${toUpload.length}...`;
      const fd = new FormData();
      fd.append("file", file);
      try {
        const res = await fetch("/api/marketplace/upload-photo", { method: "POST", body: fd });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.url) {
          mktState.uploadedPhotos.push(data.url);
          renderSellPhotosPreview();
        } else {
          errors.push(`${file.name}: ${data.detail || "No se pudo subir"}`);
        }
      } catch (e) {
        errors.push(`${file.name}: Error de conexión`);
      }
    }

    const inputEl = document.getElementById("sellVehiclePhotosInput");
    if (inputEl) inputEl.value = "";
    renderSellPhotosPreview();

    if (errors.length && errEl) {
      errEl.textContent = `⚠️ Algunas fotos no se subieron: ${errors.join(" | ")}`;
      errEl.style.display = "block";
    }
  }

  async function handleSellVehicleSubmit(e) {
    e.preventDefault();
    const submitBtn = document.getElementById("btnSubmitSellVehicle");
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = "Enviando...";
    }

    const payload = {
      marca: document.getElementById("svMarca").value,
      modelo_vehiculo: document.getElementById("svModelo").value.trim(),
      anio: Number(document.getElementById("svAnio").value),
      version: document.getElementById("svVersion").value.trim() || null,
      subcategoria: document.getElementById("svSubcategoria").value,
      estado_vehiculo: document.getElementById("svEstado").value,
      moneda: document.getElementById("svMoneda").value,
      precio: Number(document.getElementById("svPrecio").value),
      kilometraje: Number(document.getElementById("svKm").value || 0),
      transmision: document.getElementById("svTransmision").value,
      combustible: document.getElementById("svCombustible").value,
      color: document.getElementById("svColor").value.trim() || null,
      motor: document.getElementById("svMotor").value.trim() || null,
      ubicacion: document.getElementById("svUbicacion").value.trim(),
      soat_vigente: document.getElementById("svSoat").checked,
      revision_tecnica: document.getElementById("svRevTec").checked,
      unico_dueno: document.getElementById("svUnicoDueno").checked,
      negociable: document.getElementById("svNegociable").checked,
      descripcion: document.getElementById("svDescripcion").value.trim() || null,
      fotos: mktState.uploadedPhotos,
      vendedor_nombre: document.getElementById("svVendedorNombre").value.trim(),
      vendedor_telefono: document.getElementById("svVendedorTel").value.trim(),
      vendedor_tipo: document.getElementById("svVendedorTipo").value,
    };

    try {
      const res = await fetch("/api/marketplace/vehicles/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "No se pudo enviar tu auto");

      document.getElementById("formSellVehicle").reset();
      mktState.uploadedPhotos = [];
      renderSellPhotosPreview();
      closeSellModal();

      if (window.KipuStore && window.KipuStore.showToast) {
        window.KipuStore.showToast("🚗 ¡Auto enviado a revisión!", data.message || "Lo publicaremos al aprobarlo.");
      } else {
        alert(data.message || "¡Tu auto fue enviado a revisión!");
      }
    } catch (err) {
      alert(`Error: ${err.message}`);
    } finally {
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = "🚀 Enviar Auto a Revisión";
      }
    }
  }

  function populateSelect(id, options, placeholder) {
    const el = document.getElementById(id);
    if (!el) return;
    const head = placeholder ? `<option value="">${escapeHtml(placeholder)}</option>` : "";
    el.innerHTML = head + options.map((o) => `<option value="${escapeHtml(o)}">${escapeHtml(o)}</option>`).join("");
  }

  function setCategory(slug) {
    mktState.activeCategory = slug;
    mktState.activeSubcategory = "all";

    document.querySelectorAll(".mkt-cat-pill").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.cat === slug);
    });

    const vfPanel = document.getElementById("vehicleFiltersPanel");
    const genBar = document.getElementById("generalFilterBar");
    const isVeh = slug === "Vehículos";
    if (vfPanel) vfPanel.style.display = isVeh ? "block" : "none";
    if (genBar) genBar.style.display = isVeh ? "none" : "flex";

    document.querySelectorAll(".vf-subcat-chip").forEach((b) => {
      b.classList.toggle("active", b.dataset.sub === "all");
    });

    if (window.KipuStore && window.KipuStore.rerender) {
      window.KipuStore.rerender();
    }
  }

  async function initMarketplace() {
    // 1. Actualizar enlace a página de Facebook desde /api/store/config
    try {
      const cfgRes = await fetch("/api/store/config");
      if (cfgRes.ok) {
        const cfg = await cfgRes.json();
        const fbBtn = document.getElementById("btnHeaderFacebook");
        const fbLbl = document.getElementById("headerFbLabel");
        if (fbBtn && cfg.facebook_page_url) fbBtn.href = cfg.facebook_page_url;
        if (fbLbl && cfg.facebook_page_name) fbLbl.textContent = cfg.facebook_page_name;
      }
    } catch (e) {}

    // 2. Cargar categorías y opciones de vehículos
    try {
      const res = await fetch("/api/marketplace/categories");
      if (res.ok) {
        const data = await res.json();
        mktState.taxonomy = data;

        const bar = document.getElementById("mktCategoriesBar");
        if (bar) {
          const pillsHtml = [
            `<button type="button" class="mkt-cat-pill active" data-cat="all">🌐 Todos <span class="mkt-cat-count">${data.total_active || 0}</span></button>`,
            ...(data.categories || []).map(
              (c) =>
                `<button type="button" class="mkt-cat-pill ${c.featured ? "featured" : ""}" data-cat="${escapeHtml(c.slug)}">${c.icon || "📦"} ${escapeHtml(c.label)} <span class="mkt-cat-count">${c.count || 0}</span></button>`
            ),
          ].join("");
          bar.innerHTML = pillsHtml;
          bar.querySelectorAll(".mkt-cat-pill").forEach((btn) => {
            btn.addEventListener("click", () => setCategory(btn.dataset.cat));
          });
        }

        // Subcategorías de vehículos
        const vehCat = (data.categories || []).find((c) => c.slug === "Vehículos");
        const subRow = document.getElementById("vfSubcatsRow");
        if (vehCat && subRow) {
          const subs = vehCat.subcategories || [];
          subRow.innerHTML = [
            `<button type="button" class="vf-subcat-chip active" data-sub="all">Todos los vehículos</button>`,
            ...subs.map((s) => `<button type="button" class="vf-subcat-chip" data-sub="${escapeHtml(s)}">${escapeHtml(s)}</button>`),
          ].join("");
          subRow.querySelectorAll(".vf-subcat-chip").forEach((btn) => {
            btn.addEventListener("click", () => {
              mktState.activeSubcategory = btn.dataset.sub;
              subRow.querySelectorAll(".vf-subcat-chip").forEach((b) => b.classList.toggle("active", b === btn));
              if (window.KipuStore) window.KipuStore.rerender();
            });
          });
          populateSelect("svSubcategoria", subs);
        }

        const opts = data.vehicle_options || {};
        populateSelect("vfMarca", opts.brands || [], "Todas las marcas");
        populateSelect("vfTransmision", opts.transmissions || [], "Todas");
        populateSelect("vfCombustible", opts.fuels || [], "Todos");
        populateSelect("svMarca", opts.brands || []);
        populateSelect("svTransmision", opts.transmissions || []);
        populateSelect("svCombustible", opts.fuels || []);
        populateSelect("svEstado", opts.conditions || []);
      }
    } catch (e) {
      console.warn("No se pudieron cargar categorías del Marketplace:", e);
    }

    // 3. Listeners de filtros de vehículos
    const bindFilter = (id, key) => {
      const el = document.getElementById(id);
      if (!el) return;
      const evt = el.tagName === "SELECT" ? "change" : "input";
      el.addEventListener(evt, () => {
        mktState.vehicleFilters[key] = el.value;
        if (window.KipuStore) window.KipuStore.rerender();
      });
    };
    bindFilter("vfMarca", "marca");
    bindFilter("vfAnioMin", "anioMin");
    bindFilter("vfAnioMax", "anioMax");
    bindFilter("vfPrecioMin", "precioMin");
    bindFilter("vfPrecioMax", "precioMax");
    bindFilter("vfTransmision", "transmision");
    bindFilter("vfCombustible", "combustible");
    bindFilter("vfUbicacion", "ubicacion");
    bindFilter("vfSort", "sort");

    const resetBtn = document.getElementById("btnResetVehicleFilters");
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        mktState.activeSubcategory = "all";
        Object.keys(mktState.vehicleFilters).forEach((k) => (mktState.vehicleFilters[k] = k === "sort" ? "recientes" : ""));
        ["vfMarca", "vfAnioMin", "vfAnioMax", "vfPrecioMin", "vfPrecioMax", "vfTransmision", "vfCombustible", "vfUbicacion"].forEach((id) => {
          const el = document.getElementById(id);
          if (el) el.value = "";
        });
        const sortEl = document.getElementById("vfSort");
        if (sortEl) sortEl.value = "recientes";
        document.querySelectorAll(".vf-subcat-chip").forEach((b) => b.classList.toggle("active", b.dataset.sub === "all"));
        if (window.KipuStore) window.KipuStore.rerender();
      });
    }

    // 4. Listeners modales
    ["btnOpenSellVehicle", "btnBannerSellVehicle"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener("click", openSellModal);
    });
    ["btnCloseSellVehicle", "btnCancelSellVehicle"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener("click", closeSellModal);
    });

    const photosInput = document.getElementById("sellVehiclePhotosInput");
    const dropzone = document.getElementById("sellUploadDropzone");
    const dropTrigger = document.getElementById("sellDropzoneTrigger");
    const pickBtn = document.getElementById("btnPickSellPhotos");

    if (photosInput) {
      photosInput.addEventListener("change", (e) => handleSellPhotosUpload(e.target.files));
    }
    if (pickBtn && photosInput) {
      pickBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        photosInput.click();
      });
    }
    if (dropTrigger && photosInput) {
      dropTrigger.addEventListener("click", () => photosInput.click());
    }
    if (dropzone) {
      ["dragenter", "dragover"].forEach((evName) => {
        dropzone.addEventListener(evName, (e) => {
          e.preventDefault();
          e.stopPropagation();
          dropzone.classList.add("drag-over");
        });
      });
      ["dragleave", "drop"].forEach((evName) => {
        dropzone.addEventListener(evName, (e) => {
          e.preventDefault();
          e.stopPropagation();
          dropzone.classList.remove("drag-over");
        });
      });
      dropzone.addEventListener("drop", (e) => {
        const dtFiles = e.dataTransfer && e.dataTransfer.files;
        if (dtFiles && dtFiles.length) handleSellPhotosUpload(dtFiles);
      });
    }

    document.addEventListener("keydown", (e) => {
      const detailModal = document.getElementById("vehicleDetailModal");
      if (!detailModal || detailModal.style.display !== "flex") return;
      if (e.key === "ArrowLeft") {
        mktState.detailPhotoIdx = (mktState.detailPhotoIdx - 1 + mktState.detailPhotos.length) % Math.max(1, mktState.detailPhotos.length);
        updateDetailPhoto();
      } else if (e.key === "ArrowRight") {
        mktState.detailPhotoIdx = (mktState.detailPhotoIdx + 1) % Math.max(1, mktState.detailPhotos.length);
        updateDetailPhoto();
      } else if (e.key === "Escape") {
        detailModal.style.display = "none";
      }
    });

    const sellForm = document.getElementById("formSellVehicle");
    if (sellForm) sellForm.addEventListener("submit", handleSellVehicleSubmit);

    const closeDetail = document.getElementById("btnCloseVehicleDetail");
    if (closeDetail) {
      closeDetail.addEventListener("click", () => {
        document.getElementById("vehicleDetailModal").style.display = "none";
      });
    }
    const prevBtn = document.getElementById("vdPrevPhoto");
    const nextBtn = document.getElementById("vdNextPhoto");
    if (prevBtn) {
      prevBtn.addEventListener("click", () => {
        mktState.detailPhotoIdx = (mktState.detailPhotoIdx - 1 + mktState.detailPhotos.length) % Math.max(1, mktState.detailPhotos.length);
        updateDetailPhoto();
      });
    }
    if (nextBtn) {
      nextBtn.addEventListener("click", () => {
        mktState.detailPhotoIdx = (mktState.detailPhotoIdx + 1) % Math.max(1, mktState.detailPhotos.length);
        updateDetailPhoto();
      });
    }

    const saveBtn = document.getElementById("vdBtnSave");
    if (saveBtn) {
      saveBtn.addEventListener("click", () => {
        const it = mktState.currentDetailItem;
        if (!it) return;
        if (mktState.favorites.has(it.id)) {
          mktState.favorites.delete(it.id);
          saveBtn.textContent = "♡ Guardar";
        } else {
          mktState.favorites.add(it.id);
          saveBtn.textContent = "♥ Guardado";
        }
        localStorage.setItem("kipustock_favs", JSON.stringify(Array.from(mktState.favorites)));
      });
    }

    const shareBtn = document.getElementById("vdBtnShare");
    if (shareBtn) {
      shareBtn.addEventListener("click", async () => {
        const it = mktState.currentDetailItem;
        if (!it) return;
        const url = `${window.location.origin}/anuncio/${it.id}`;
        try {
          await navigator.clipboard.writeText(url);
          if (window.KipuStore) window.KipuStore.showToast("🔗 Enlace copiado", "Pégalo en tu página de Facebook KIPUSTOCK para mostrar la tarjeta con foto.");
        } catch {
          prompt("Copia este enlace para Facebook:", url);
        }
      });
    }

    // 5. Deep link: /tienda?anuncio=ID o /tienda?categoria=Vehículos
    const params = new URLSearchParams(window.location.search);
    const catParam = params.get("categoria");
    if (catParam) setCategory(catParam);

    const anuncioId = params.get("anuncio");
    if (anuncioId) {
      try {
        const res = await fetch(`/api/marketplace/listings/${encodeURIComponent(anuncioId)}`);
        if (res.ok) {
          const data = await res.json();
          if (data.listing) openVehicleDetail(data.listing);
        }
      } catch (e) {}
    }
  }

  window.KipuMarketplace = {
    getActiveCategory: () => mktState.activeCategory,
    shouldHandleRender: () => mktState.activeCategory === "Vehículos",
    renderActiveCategory,
    buildVehicleCard,
    setCategory,
    openVehicleDetail,
  };

  document.addEventListener("DOMContentLoaded", initMarketplace);
})();
