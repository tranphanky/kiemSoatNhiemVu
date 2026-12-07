/* ==========================================================================
   Siêu Trợ Lý Trạm Y Tế — Frontend SPA Controller
   ========================================================================== */

(() => {
  "use strict";

  const state = {
    view: "chat",
    stats: {},
    settings: {},
    stationProfile: {},
    documentTypes: {},
    documents: [],
    conversations: [],
    activeConversationId: null,
    messages: [],
    drafts: [],
    activeDraft: null,
    dailyUsage: { date: "", total_calls: 0, models: [] },
    cacheStats: { entries: 0, hits: 0 },
    markerStatus: { available: false, version: "", message: "" },
    activeMarkdownDocId: null,
    isMarkdownEditMode: false,
    isSendingChat: false,
    isUploading: false,
    isGeneratingDraft: false,
  };

  // ---------- Crisp Verification SVG Icons ----------

  const ICON_GREEN_TICK = `
    <svg class="verify-tick-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="12" cy="12" r="10" fill="#059669" />
      <path d="M7.5 12.4l2.9 2.9 6.1-6.2" stroke="#ffffff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />
    </svg>`;

  const ICON_YELLOW_TICK = `
    <svg class="verify-tick-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="12" cy="12" r="10" fill="#d97706" />
      <path d="M7.8 12.3l2.7 2.7 5.8-5.9" stroke="#ffffff" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" />
    </svg>`;

  // ---------- Utilities ----------

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatNumber(n) {
    return Number(n || 0).toLocaleString("vi-VN");
  }

  function formatBytes(bytes) {
    const b = Number(bytes || 0);
    if (b < 1024) return `${b} B`;
    if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
    return `${(b / (1024 * 1024)).toFixed(1)} MB`;
  }

  function renderMarkdown(md) {
    const raw = String(md || "");
    const lines = raw.split(/\r?\n/);
    const html = [];
    let inUl = false;
    let inOl = false;
    let tableRows = [];

    const flushLists = () => {
      if (inUl) {
        html.push("</ul>");
        inUl = false;
      }
      if (inOl) {
        html.push("</ol>");
        inOl = false;
      }
    };

    const flushTable = () => {
      if (!tableRows.length) return;
      const rows = tableRows.filter((r) => !/^\|[\s\-:|]+\|$/.test(r.trim()));
      if (rows.length) {
        const parseRow = (r) =>
          r
            .trim()
            .replace(/^\||\|$/g, "")
            .split("|")
            .map((c) => inlineMd(c.trim()));
        const head = parseRow(rows[0]);
        html.push("<table><thead><tr>" + head.map((c) => `<th>${c}</th>`).join("") + "</tr></thead><tbody>");
        for (let i = 1; i < rows.length; i++) {
          const cells = parseRow(rows[i]);
          html.push("<tr>" + cells.map((c) => `<td>${c}</td>`).join("") + "</tr>");
        }
        html.push("</tbody></table>");
      }
      tableRows = [];
    };

    const inlineMd = (text) => {
      let s = escapeHtml(text);
      s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
      s = s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
      s = s.replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>");
      return s;
    };

    for (const line of lines) {
      const trimmed = line.trim();

      if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
        flushLists();
        tableRows.push(trimmed);
        continue;
      } else {
        flushTable();
      }

      if (!trimmed) {
        flushLists();
        continue;
      }

      const hMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
      if (hMatch) {
        flushLists();
        const level = Math.min(4, hMatch[1].length + 1);
        html.push(`<h${level} style="margin: 10px 0 6px;">${inlineMd(hMatch[2])}</h${level}>`);
        continue;
      }

      const imgMatch = trimmed.match(/^!\[([^\]]*)\]\((\/api\/assets\/file\/[^)\s]+)\)$/);
      if (imgMatch) {
        flushLists();
        const alt = escapeHtml(imgMatch[1] || "Hình ảnh tài liệu");
        const src = escapeHtml(imgMatch[2]);
        html.push(
          `<figure class="md-asset-figure"><img src="${src}" alt="${alt}" loading="lazy" /><figcaption>${alt}</figcaption></figure>`
        );
        continue;
      }

      if (trimmed.startsWith("> ")) {
        flushLists();
        html.push(`<blockquote>${inlineMd(trimmed.slice(2))}</blockquote>`);
        continue;
      }

      const ulMatch = trimmed.match(/^[-*•]\s+(.+)$/);
      if (ulMatch) {
        if (inOl) {
          html.push("</ol>");
          inOl = false;
        }
        if (!inUl) {
          html.push("<ul>");
          inUl = true;
        }
        html.push(`<li>${inlineMd(ulMatch[1])}</li>`);
        continue;
      }

      const olMatch = trimmed.match(/^\d+[.)]\s+(.+)$/);
      if (olMatch) {
        if (inUl) {
          html.push("</ul>");
          inUl = false;
        }
        if (!inOl) {
          html.push("<ol>");
          inOl = true;
        }
        html.push(`<li>${inlineMd(olMatch[1])}</li>`);
        continue;
      }

      flushLists();
      html.push(`<p>${inlineMd(trimmed)}</p>`);
    }

    flushLists();
    flushTable();
    return html.join("\n");
  }

  function showToast(message, type = "info") {
    const stack = $("toast-stack");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, 3800);
  }

  async function api(url, options = {}) {
    const resp = await fetch(url, options);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || data.message || `Lỗi máy chủ (${resp.status})`);
    }
    return data;
  }

  // ---------- Navigation ----------

  function switchView(viewName) {
    state.view = viewName;
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.view === viewName);
    });
    document.querySelectorAll(".view-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `view-${viewName}`);
    });
    $("sidebar").classList.remove("open");
  }

  // ---------- Sidebar & Global Chrome ----------

  function renderGlobalStatus() {
    const prof = state.stationProfile || {};
    $("sidebar-station-name").textContent = prof.station_name || "Trạm Y tế cơ sở";

    const stats = state.stats || {};
    $("badge-docs").textContent = stats.doc_count || 0;
    $("badge-drafts").textContent = stats.draft_count || 0;

    $("stat-docs").textContent = formatNumber(stats.doc_count);
    $("stat-chunks").textContent = formatNumber(stats.total_chunks);
    $("stat-tokens").textContent = formatNumber(stats.total_tokens);
    $("stat-green").textContent = formatNumber(stats.green_answers);
    $("stat-green-sub").textContent = `Trên ${formatNumber(stats.assistant_answers)} lượt hỏi đáp`;

    const set = state.settings || {};
    const dot = $("ai-status-dot");
    const label = $("ai-status-label");
    if (set.ai_ready) {
      dot.className = "status-dot ready";
      label.textContent = set.active_model_label || "AI đã sẵn sàng";
    } else {
      dot.className = "status-dot local";
      label.textContent = "Tra cứu cục bộ (Chưa có API Key)";
    }
    const warnBar = $("chat-ai-warning-bar");
    if (warnBar) {
      warnBar.classList.toggle("hidden", Boolean(set.ai_ready));
    }
    $("ai-status-meta").textContent = `${formatNumber(stats.doc_count)} tài liệu • ${formatNumber(stats.total_chunks)} đoạn tri thức`;
  }

  function renderConversations() {
    const list = $("conv-list");
    if (!state.conversations.length) {
      list.innerHTML = `<div class="empty-state" style="padding: 14px 6px; font-size: 12.5px;">Chưa có cuộc hỏi đáp nào</div>`;
      return;
    }

    list.innerHTML = state.conversations
      .map(
        (c) => `
      <div class="conv-item ${c.id === state.activeConversationId ? "active" : ""}" data-conv-id="${c.id}">
        <span class="conv-title" title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</span>
        <button class="conv-delete" type="button" data-del-conv="${c.id}" title="Xóa hội thoại">&times;</button>
      </div>`
      )
      .join("");

    list.querySelectorAll(".conv-item").forEach((el) => {
      el.addEventListener("click", async (e) => {
        if (e.target.closest("[data-del-conv]")) return;
        const cid = Number(el.dataset.convId);
        await openConversation(cid);
        switchView("chat");
      });
    });

    list.querySelectorAll("[data-del-conv]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const cid = Number(btn.dataset.delConv);
        try {
          await api(`/api/conversations/${cid}`, { method: "DELETE" });
          state.conversations = state.conversations.filter((c) => c.id !== cid);
          if (state.activeConversationId === cid) {
            state.activeConversationId = null;
            state.messages = [];
            renderChatStream();
          }
          renderConversations();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  async function openConversation(convId) {
    try {
      const data = await api(`/api/conversations/${convId}/messages`);
      state.activeConversationId = convId;
      state.messages = data.messages || [];
      renderConversations();
      renderChatStream();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function startNewChat() {
    state.activeConversationId = null;
    state.messages = [];
    renderConversations();
    renderChatStream();
    $("chat-input").focus();
  }

  // ---------- Chat Stream Rendering ----------

  function renderChatStream() {
    const stream = $("chat-stream");
    if (!state.messages.length) {
      const hasDocs = (state.stats.doc_count || 0) > 0;
      stream.innerHTML = `
        <div class="chat-welcome">
          <h2 class="welcome-title">Xin chào cán bộ ${escapeHtml(state.stationProfile.station_name || "Trạm Y tế")}</h2>
          <p class="welcome-desc">
            Siêu Trợ Lý AI kết hợp <strong>trí tuệ phân tích chuyên sâu của AI</strong> + <strong>thời gian thực</strong> + <strong>Kho Kiến thức Trạm Y tế đã học</strong> (không đọc lại toàn bộ tệp gốc), tự động phân biệt rõ độ xác thực bằng Tích Xanh &amp; Tích Vàng.
          </p>

          <div class="legend-strip">
            <div class="legend-item green">
              ${ICON_GREEN_TICK}
              <span><strong>Tích Xanh (100%):</strong> Chính xác tuyệt đối từ tài liệu Trạm đã học hoặc dữ liệu hệ thống thời gian thực</span>
            </div>
            <div class="legend-item yellow">
              ${ICON_YELLOW_TICK}
              <span><strong>Tích Vàng (Phân tích AI):</strong> Độ tin cậy cao — kết hợp suy luận, phân tích hoặc kiến thức mở rộng của AI</span>
            </div>
          </div>

          ${
            !hasDocs
              ? `<div style="margin-bottom: 18px; padding: 12px 14px; border-radius: 10px; background: var(--brand-50); border: 1px solid var(--brand-100); display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;">
                  <div style="font-size: 13px; color: var(--brand-700);">
                    <strong>Kho Kiến thức đang trống.</strong> Bạn vẫn có thể hỏi AI mọi vấn đề ngay lập tức, hoặc tải tài liệu của Trạm / nạp 3 tài liệu mẫu để AI phân tích sát thực tế Trạm.
                  </div>
                  <div style="display: flex; gap: 8px;">
                    <button class="btn btn-primary btn-sm" id="welcome-load-samples" type="button">Nạp 3 tài liệu mẫu</button>
                    <button class="btn btn-secondary btn-sm" id="welcome-goto-kb" type="button">Tải tài liệu của tôi</button>
                  </div>
                </div>`
              : ""
          }

          <div class="quick-prompts">
            <button class="prompt-chip" type="button" data-q="Hôm nay là ngày bao nhiêu, thứ mấy? Dựa trên các tài liệu đã học của Trạm, sắp tới tôi cần chú ý lịch tiêm hay hạn nộp báo cáo nào không?">
              <small>Thời gian thực + Rà soát việc cần làm</small>
              Hôm nay ngày bao nhiêu và sắp tới có lịch tiêm / hạn báo cáo nào không?
            </button>
            <button class="prompt-chip" type="button" data-q="Hãy phân tích tổng quan toàn bộ tài liệu hiện có trong Kho Kiến thức của Trạm Y tế và tóm tắt các điểm quan trọng nhất.">
              <small>Phân tích tổng thể bằng AI</small>
              Phân tích tổng quan toàn bộ tài liệu đã nạp vào Kho Kiến thức Trạm
            </button>
            <button class="prompt-chip" type="button" data-q="Lịch tiêm chủng mở rộng hàng tháng tại Trạm Y tế là ngày nào và quy trình 4 bước gồm những gì?">
              <small>Tra cứu Tiêm chủng (Tích Xanh)</small>
              Lịch tiêm chủng mở rộng hàng tháng và quy trình 4 bước một chiều?
            </button>
            <button class="prompt-chip" type="button" data-q="Phân tích nguy cơ dịch sốt xuất huyết và đề xuất kế hoạch hành động thực tế cho Trạm Y tế trong tuần này.">
              <small>Kết hợp Tài liệu Trạm + Tư vấn AI</small>
              Phân tích phòng chống sốt xuất huyết và đề xuất kế hoạch hành động
            </button>
          </div>
        </div>`;

      stream.querySelectorAll(".prompt-chip").forEach((chip) => {
        chip.addEventListener("click", () => {
          $("chat-input").value = chip.dataset.q;
          submitChatQuestion();
        });
      });

      const sampleBtn = $("welcome-load-samples");
      if (sampleBtn) sampleBtn.addEventListener("click", handleLoadSamples);
      const gotoKbBtn = $("welcome-goto-kb");
      if (gotoKbBtn) gotoKbBtn.addEventListener("click", () => switchView("knowledge"));
      return;
    }

    stream.innerHTML = state.messages.map((m) => renderMessageHtml(m)).join("");

    // Bind citation expanders
    stream.querySelectorAll(".citations-toggle").forEach((btn) => {
      btn.addEventListener("click", () => {
        const listEl = btn.nextElementSibling;
        const expanded = !listEl.classList.contains("hidden");
        listEl.classList.toggle("hidden", expanded);
        btn.querySelector(".toggle-label").textContent = expanded
          ? `Xem nguồn trích dẫn (${btn.dataset.count})`
          : `Ẩn nguồn trích dẫn (${btn.dataset.count})`;
      });
    });

    stream.scrollTop = stream.scrollHeight;
  }

  function renderMessageHtml(msg) {
    if (msg.role === "user") {
      return `
        <div class="msg-row user">
          <div class="msg-bubble-user">${escapeHtml(msg.content)}</div>
        </div>`;
    }

    const isGreen = msg.verification === "green";
    const levelClass = isGreen ? "green" : "yellow";
    const icon = isGreen ? ICON_GREEN_TICK : ICON_YELLOW_TICK;
    const badgeLabel = isGreen
      ? `Chính xác 100% • Đã xác thực từ tài liệu Trạm`
      : `Tin cậy cao (${msg.confidence_percent || 80}%) • Cần kiểm tra xác nhận`;

    const stats = msg.retrieval_stats || {};
    let tokenBadge = "";
    const pillParts = [];
    if (stats.model_used) {
      pillParts.push(escapeHtml(stats.model_used));
    }
    if (stats.visual_inspected && stats.visual_inspected.length) {
      pillParts.push(`Soi gốc: ${stats.visual_inspected.length} ảnh/trang`);
    }
    if (stats.total_chunks > 0) {
      pillParts.push(`Tra cứu ${stats.elapsed_ms || 0}ms`);
      pillParts.push(`Lọc ${stats.retrieved_chunks || 0}/${stats.total_chunks} đoạn`);
      pillParts.push(`Tiết kiệm ${stats.token_saved_percent ?? 0}% token`);
    }
    if (pillParts.length) {
      tokenBadge = `<span class="token-pill" title="Hệ thống chỉ lọc đúng các đoạn tri thức liên quan, không đọc lại toàn bộ tệp gốc">
        ${pillParts.join(" • ")}
      </span>`;
    }

    const visualStripHtml =
      stats.visual_inspected && stats.visual_inspected.length
        ? `<div class="visual-inspected-strip">
            <strong>Đã soi trực tiếp bản gốc bằng Vision (${stats.visual_inspected.length}):</strong>
            ${stats.visual_inspected.map((lbl) => escapeHtml(lbl)).join(" • ")}
          </div>`
        : "";

    const noteHtml =
      msg.verification_reason || msg.missing_info
        ? `<div class="verify-note-box ${levelClass}">
            <strong>${isGreen ? "Căn cứ xác thực:" : "Lưu ý cần kiểm tra:"}</strong>
            ${escapeHtml(msg.verification_reason || "")}
            ${msg.missing_info ? `<div style="margin-top: 4px;"><strong>Thông tin chưa có trong kho tài liệu:</strong> ${escapeHtml(msg.missing_info)}</div>` : ""}
          </div>`
        : "";

    const citations = msg.citations || [];
    const citationsHtml = citations.length
      ? `<div class="citations-section">
          <button class="citations-toggle" type="button" data-count="${citations.length}">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
              <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
              <polyline points="14 2 14 8 20 8" />
            </svg>
            <span class="toggle-label">Xem nguồn trích dẫn (${citations.length})</span>
          </button>
          <div class="citations-list hidden">
            ${citations
              .map(
                (c) => `
              <div class="citation-item">
                <div class="citation-meta">
                  <span>${escapeHtml(c.document_name)}</span>
                  <span class="citation-loc">${escapeHtml(c.location || "")}</span>
                </div>
                <div class="citation-quote">"${escapeHtml(c.quote || c.excerpt || "")}"</div>
              </div>`
              )
              .join("")}
          </div>
        </div>`
      : "";

    return `
      <div class="msg-row assistant">
        <div class="msg-card-ai">
          <div class="verify-bar ${levelClass}">
            <div class="verify-badge ${levelClass}">
              ${icon}
              <span>${badgeLabel}</span>
            </div>
            ${tokenBadge}
          </div>
          <div class="msg-body">${renderMarkdown(msg.content)}</div>
          ${noteHtml}
          ${visualStripHtml}
          ${citationsHtml}
        </div>
      </div>`;
  }

  async function submitChatQuestion() {
    if (state.isSendingChat) return;
    const input = $("chat-input");
    const question = input.value.trim();
    if (!question) return;

    const visualVerify = Boolean($("chat-visual-verify")?.checked);

    state.isSendingChat = true;
    const btn = $("btn-send-chat");
    btn.disabled = true;
    input.value = "";

    // Optimistic UI render
    const tempUser = { role: "user", content: question };
    state.messages.push(tempUser);
    renderChatStream();

    const stream = $("chat-stream");
    const loadingEl = document.createElement("div");
    loadingEl.className = "msg-row assistant";
    loadingEl.id = "chat-loading-row";
    loadingEl.innerHTML = `
      <div class="msg-card-ai" style="padding: 14px 18px; color: var(--text-muted); font-size: 13.5px;">
        ${
          visualVerify
            ? "Đang tra cứu &amp; soi trực tiếp trang/ảnh gốc bằng Gemini Vision"
            : "Đang tra cứu chỉ mục tri thức &amp; kiểm chứng độ chính xác"
        }<span class="loading-dots"></span>
      </div>`;
    stream.appendChild(loadingEl);
    stream.scrollTop = stream.scrollHeight;

    try {
      const category = $("chat-category-filter").value;
      const data = await api("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          question,
          conversation_id: state.activeConversationId,
          category_filter: category === "all" ? null : category,
          visual_verify: visualVerify,
        }),
      });
      state.activeConversationId = data.conversation_id;
      state.conversations = data.conversations || state.conversations;
      state.stats = data.stats || state.stats;
      if (data.daily_usage) state.dailyUsage = data.daily_usage;
      if (data.cache_stats) state.cacheStats = data.cache_stats;

      // Replace optimistic turn with persisted verified messages
      state.messages.pop();
      state.messages.push(data.user_message, data.assistant_message);
      renderConversations();
      renderGlobalStatus();
      renderDailyUsage();
      renderChatStream();
    } catch (err) {
      loadingEl.remove();
      showToast(err.message, "error");
    } finally {
      state.isSendingChat = false;
      btn.disabled = false;
      input.focus();
    }
  }

  // ---------- Knowledge Base ----------

  function renderDocumentsTable() {
    const tbody = $("docs-table-body");
    if (!state.documents.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="empty-state">Chưa có tài liệu nào. Hãy kéo thả tệp PDF, Word, Excel, Ảnh, Video vào khung trên hoặc bấm "Nạp 3 tài liệu mẫu".</td></tr>`;
      return;
    }

    tbody.innerHTML = state.documents
      .map((d) => {
        const isReady = d.status === "ready";
        const statusHtml = isReady
          ? `<span class="status-pill ready">Đã học • Không đọc lại</span>`
          : `<span class="status-pill error" title="${escapeHtml(d.error_message)}">Lỗi xử lý</span>`;
        const topics = (d.key_topics || [])
          .slice(0, 4)
          .map((t) => `<span style="font-size: 11px; color: var(--brand-700); background: var(--brand-50); padding: 1px 6px; border-radius: 4px;">#${escapeHtml(t)}</span>`)
          .join(" ");

        return `
          <tr>
            <td>
              <div style="font-weight: 600; color: var(--text-primary);">${escapeHtml(d.filename)}</div>
              <div class="doc-summary-text">${escapeHtml(d.summary || d.error_message || "")}</div>
              ${topics ? `<div style="margin-top: 5px; display: flex; gap: 4px; flex-wrap: wrap;">${topics}</div>` : ""}
              <div style="font-size: 11.5px; color: var(--text-muted); margin-top: 4px;">
                ${formatBytes(d.file_size)} • ${escapeHtml(d.extraction_method || "")}
              </div>
            </td>
            <td><span class="kind-pill">${escapeHtml(d.file_kind)}</span></td>
            <td>${escapeHtml(d.category)}</td>
            <td>
              <strong>${formatNumber(d.chunk_count)}</strong> đoạn<br />
              <span style="font-size: 11.5px; color: var(--text-muted);">~${formatNumber(d.estimated_tokens)} token</span>
            </td>
            <td>${statusHtml}</td>
            <td style="text-align: right; white-space: nowrap;">
              ${isReady ? `<button class="btn btn-primary btn-sm" data-view-md="${d.id}" type="button">Xem / Sửa .md</button>` : ""}
              ${isReady ? `<button class="btn btn-secondary btn-sm" data-inspect-doc="${d.id}" type="button">Đoạn đã học</button>` : ""}
              <button class="btn btn-danger-ghost btn-sm" data-del-doc="${d.id}" type="button">Xóa</button>
            </td>
          </tr>`;
      })
      .join("");

    tbody.querySelectorAll("[data-view-md]").forEach((btn) => {
      btn.addEventListener("click", () => openMarkdownModal(Number(btn.dataset.viewMd)));
    });

    tbody.querySelectorAll("[data-inspect-doc]").forEach((btn) => {
      btn.addEventListener("click", () => openChunksModal(Number(btn.dataset.inspectDoc)));
    });

    tbody.querySelectorAll("[data-del-doc]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const docId = Number(btn.dataset.delDoc);
        if (!confirm("Xóa tài liệu này khỏi Kho Kiến thức?")) return;
        try {
          const data = await api(`/api/documents/${docId}`, { method: "DELETE" });
          state.documents = state.documents.filter((d) => d.id !== docId);
          state.stats = data.stats || state.stats;
          renderDocumentsTable();
          renderGlobalStatus();
          showToast("Đã xóa tài liệu khỏi Kho Kiến thức.", "success");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  async function openMarkdownModal(docId) {
    try {
      const data = await api(`/api/documents/${docId}/markdown`);
      const doc = data.document;
      const md = data.markdown || "";
      state.activeMarkdownDocId = docId;
      state.isMarkdownEditMode = false;

      $("md-modal-title").textContent = `${doc.filename} → Markdown (.md)`;
      $("md-modal-sub").textContent = `${doc.extraction_method || ""} • ${formatNumber(md.length)} ký tự • ${doc.chunk_count} đoạn tri thức`;
      $("md-raw-editor").value = md;
      $("md-rendered-view").innerHTML = renderMarkdown(md);
      $("md-rendered-view").classList.remove("hidden");
      $("md-raw-editor").classList.add("hidden");
      $("btn-md-save-reindex").classList.add("hidden");
      $("btn-md-toggle-view").textContent = "Chế độ Sửa mã .md";
      $("markdown-modal").classList.add("open");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function toggleMarkdownEditMode() {
    state.isMarkdownEditMode = !state.isMarkdownEditMode;
    if (state.isMarkdownEditMode) {
      $("md-rendered-view").classList.add("hidden");
      $("md-raw-editor").classList.remove("hidden");
      $("btn-md-save-reindex").classList.remove("hidden");
      $("btn-md-toggle-view").textContent = "Xem định dạng bảng";
    } else {
      const latestMd = $("md-raw-editor").value;
      $("md-rendered-view").innerHTML = renderMarkdown(latestMd);
      $("md-rendered-view").classList.remove("hidden");
      $("md-raw-editor").classList.add("hidden");
      $("btn-md-save-reindex").classList.add("hidden");
      $("btn-md-toggle-view").textContent = "Chế độ Sửa mã .md";
    }
  }

  async function saveMarkdownAndReindex() {
    if (!state.activeMarkdownDocId) return;
    const btn = $("btn-md-save-reindex");
    const newMd = $("md-raw-editor").value.trim();
    if (!newMd) {
      showToast("Nội dung Markdown không được để trống.", "error");
      return;
    }
    btn.disabled = true;
    btn.textContent = "Đang học lại chỉ mục...";
    try {
      const data = await api(`/api/documents/${state.activeMarkdownDocId}/markdown`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ markdown: newMd }),
      });
      state.documents = data.documents || state.documents;
      state.stats = data.stats || state.stats;
      $("md-rendered-view").innerHTML = renderMarkdown(newMd);
      renderDocumentsTable();
      renderGlobalStatus();
      showToast(data.message || "Đã lưu Markdown và học lại chỉ mục!", "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Lưu & Học lại chỉ mục";
    }
  }

  async function openChunksModal(docId) {
    try {
      const data = await api(`/api/documents/${docId}/chunks`);
      const doc = data.document;
      const chunks = data.chunks || [];
      $("chunks-modal-title").textContent = doc.filename;
      $("chunks-modal-sub").textContent = `${chunks.length} đoạn tri thức đã lập chỉ mục • ${doc.extraction_method} • Vector: ${doc.embedding_model}`;
      $("chunks-modal-body").innerHTML = chunks
        .map(
          (ch, idx) => `
          <div class="chunk-preview-box">
            <div class="chunk-preview-head">
              <span>Đoạn #${idx + 1} • ${escapeHtml(ch.location)}</span>
              <span>${escapeHtml(ch.section_title)}</span>
            </div>
            <div style="white-space: pre-wrap; line-height: 1.55;">${escapeHtml(ch.content)}</div>
          </div>`
        )
        .join("");
      $("chunks-modal").classList.add("open");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  let uploadAbortController = null;
  let uploadCancelRequested = false;

  function formatDurationMMSS(totalSeconds) {
    const s = Math.max(0, Math.floor(totalSeconds || 0));
    const mm = String(Math.floor(s / 60)).padStart(2, "0");
    const ss = String(s % 60).padStart(2, "0");
    return `${mm}:${ss}`;
  }

  function renderUploadQueue(queueItems, startMs, isRunning) {
    const total = queueItems.length;
    const okCount = queueItems.filter((x) => x.status === "done").length;
    const dupCount = queueItems.filter((x) => x.status === "duplicate").length;
    const errCount = queueItems.filter((x) => x.status === "error").length;
    const finished = okCount + dupCount + errCount;
    const activeItem = queueItems.find((x) => x.status === "running");

    const overallPct = total > 0
      ? Math.min(
          100,
          Math.round(((finished + (activeItem ? (activeItem.percent || 10) / 100 : 0)) / total) * 100)
        )
      : 0;

    const elapsedSec = (Date.now() - startMs) / 1000;
    const summaryEl = $("uq-summary");
    if (isRunning) {
      const idx = activeItem ? queueItems.indexOf(activeItem) + 1 : Math.min(total, finished + 1);
      summaryEl.textContent = `Đang xử lý tệp ${idx} / ${total} (${overallPct}%) • Đã chạy ${formatDurationMMSS(elapsedSec)}`;
    } else if (uploadCancelRequested) {
      summaryEl.textContent = `Đã dừng hàng đợi tại ${finished} / ${total} tệp (thời gian ${formatDurationMMSS(elapsedSec)})`;
    } else {
      summaryEl.textContent = `Hoàn tất xử lý ${total} tệp trong ${formatDurationMMSS(elapsedSec)}`;
    }

    const barEl = $("uq-overall-bar");
    barEl.style.width = `${isRunning ? Math.max(2, overallPct) : 100}%`;
    barEl.className = "progress-fill" + (!isRunning ? (errCount > 0 ? " has-error" : " done") : "");

    $("uq-counts").innerHTML = `
      <span>Tổng: <strong>${total}</strong></span>
      <span style="color: var(--green-text);">Thành công: <strong>${okCount}</strong></span>
      ${dupCount ? `<span>Đã có sẵn: <strong>${dupCount}</strong></span>` : ""}
      ${errCount ? `<span style="color: var(--danger-text);">Lỗi: <strong>${errCount}</strong></span>` : ""}
      <span>Còn chờ: <strong>${Math.max(0, total - finished - (activeItem ? 1 : 0))}</strong></span>`;

    const listEl = $("uq-list");
    listEl.innerHTML = queueItems
      .map((item, idx) => {
        let iconHtml = `<span style="color: var(--text-muted); font-size: 12px;">${idx + 1}</span>`;
        if (item.status === "running") {
          iconHtml = `<span class="uq-spinner" aria-hidden="true"></span>`;
        } else if (item.status === "done") {
          iconHtml = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" fill="#059669"/><path d="M7.5 12.4l2.9 2.9 6.1-6.2" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
        } else if (item.status === "duplicate") {
          iconHtml = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" fill="#64748b"/><path d="M12 8v5M12 16h.01" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/></svg>`;
        } else if (item.status === "error") {
          iconHtml = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" fill="#dc2626"/><path d="M15 9l-6 6M9 9l6 6" stroke="#fff" stroke-width="2.2" stroke-linecap="round"/></svg>`;
        } else if (item.status === "cancelled") {
          iconHtml = `<span style="color: var(--text-muted);">—</span>`;
        }

        const timeLabel =
          item.status === "running"
            ? `${Math.floor((Date.now() - item.startedAt) / 1000)}s`
            : item.elapsedText || formatBytes(item.file.size);

        const miniBar =
          item.status === "running"
            ? `<div class="uq-mini-bar"><div class="uq-mini-fill" style="width: ${Math.max(8, item.percent || 10)}%;"></div></div>`
            : "";

        return `
          <div class="uq-row ${item.status}" id="uq-row-${idx}">
            <span class="uq-icon">${iconHtml}</span>
            <div class="uq-body">
              <div class="uq-name-line">
                <span class="uq-name" title="${escapeHtml(item.file.name)}">${escapeHtml(item.file.name)}</span>
                <span class="uq-time">${escapeHtml(timeLabel)}</span>
              </div>
              <div class="uq-msg">${escapeHtml(item.message)}</div>
              ${miniBar}
            </div>
          </div>`;
      })
      .join("");

    if (activeItem) {
      const activeIdx = queueItems.indexOf(activeItem);
      const rowEl = document.getElementById(`uq-row-${activeIdx}`);
      if (rowEl && listEl.scrollHeight > listEl.clientHeight) {
        rowEl.scrollIntoView({ block: "nearest" });
      }
    }
  }

  async function uploadSingleFileStreaming(item, category, onUpdate) {
    const formData = new FormData();
    formData.append("file", item.file);
    formData.append("category", category);

    uploadAbortController = new AbortController();
    const resp = await fetch("/api/documents/upload-stream", {
      method: "POST",
      body: formData,
      signal: uploadAbortController.signal,
    });

    if (!resp.ok || !resp.body) {
      const errJson = await resp.json().catch(() => ({}));
      throw new Error(errJson.detail || `Lỗi máy chủ (${resp.status})`);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let finalResult = null;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";

      for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed) continue;
        let evt = null;
        try {
          evt = JSON.parse(trimmed);
        } catch {
          continue;
        }
        if (evt.type === "progress" || evt.type === "heartbeat") {
          item.percent = evt.percent ?? item.percent;
          item.message = evt.message || item.message;
          onUpdate();
        } else if (evt.type === "result") {
          finalResult = evt;
        } else if (evt.type === "error") {
          throw new Error(evt.error || "Không thể xử lý tệp này.");
        }
      }
    }

    return finalResult;
  }

  async function handleFileUpload(fileList) {
    if (!fileList || !fileList.length || state.isUploading) return;
    state.isUploading = true;
    uploadCancelRequested = false;

    const filesArray = Array.from(fileList);
    const category = $("upload-category").value;
    const startMs = Date.now();

    const queueItems = filesArray.map((file) => ({
      file,
      status: "pending",
      percent: 0,
      message: `Đang chờ đến lượt (${formatBytes(file.size)})...`,
      startedAt: 0,
      elapsedText: "",
    }));

    $("upload-progress-text").textContent = "";
    $("upload-queue-panel").classList.remove("hidden");
    $("btn-cancel-upload").classList.remove("hidden");
    $("btn-cancel-upload").disabled = false;
    $("btn-close-upload-queue").classList.add("hidden");

    const tickRender = () => renderUploadQueue(queueItems, startMs, true);
    tickRender();

    // Tick every 1 second so user always sees the live clock running
    const timerId = setInterval(tickRender, 1000);

    try {
      for (const item of queueItems) {
        if (uploadCancelRequested) {
          item.status = "cancelled";
          item.message = "Đã bỏ qua theo yêu cầu dừng.";
          continue;
        }

        item.status = "running";
        item.percent = 5;
        item.startedAt = Date.now();
        item.message = "Đang tải tệp lên máy chủ...";
        tickRender();

        try {
          const evt = await uploadSingleFileStreaming(item, category, tickRender);
          const sec = ((Date.now() - item.startedAt) / 1000).toFixed(1);
          item.elapsedText = `${sec}s`;

          if (evt && evt.result && evt.result.duplicate) {
            item.status = "duplicate";
            item.percent = 100;
            item.message = "Đã học trước đó — bỏ qua trùng lặp.";
          } else if (evt && evt.result && evt.result.document) {
            const doc = evt.result.document;
            item.status = "done";
            item.percent = 100;
            item.message = `Hoàn tất • ${doc.chunk_count} đoạn tri thức • ${doc.extraction_method || "Markdown (.md)"}`;
            // Refresh live document list & stats immediately after each completed file!
            state.documents = [doc, ...state.documents.filter((d) => d.id !== doc.id)];
            if (evt.stats) state.stats = evt.stats;
            renderDocumentsTable();
            renderGlobalStatus();
          } else {
            item.status = "done";
            item.percent = 100;
            item.message = "Đã xử lý xong.";
          }
        } catch (err) {
          if (err && err.name === "AbortError") {
            item.status = "cancelled";
            item.message = "Đã dừng xử lý tệp này.";
            uploadCancelRequested = true;
          } else {
            const sec = ((Date.now() - item.startedAt) / 1000).toFixed(1);
            item.elapsedText = `${sec}s`;
            item.status = "error";
            item.message = `Lỗi: ${err.message || err}`;
          }
        }
        tickRender();
      }

      // Final full sync with backend DB
      try {
        const latest = await api("/api/documents");
        state.documents = latest.documents || state.documents;
        state.stats = latest.stats || state.stats;
        renderDocumentsTable();
        renderGlobalStatus();
        renderChatStream();
      } catch {
        // Ignore transient sync error
      }

      const okCount = queueItems.filter((x) => x.status === "done").length;
      const errCount = queueItems.filter((x) => x.status === "error").length;
      if (okCount > 0) {
        showToast(`Đã học thành công ${okCount}/${queueItems.length} tài liệu!`, "success");
      }
      if (errCount > 0) {
        showToast(`Có ${errCount} tệp gặp lỗi (xem chi tiết ngay trong bảng tiến độ).`, "error");
      }
    } finally {
      clearInterval(timerId);
      uploadAbortController = null;
      state.isUploading = false;
      $("file-input").value = "";
      $("btn-cancel-upload").classList.add("hidden");
      $("btn-close-upload-queue").classList.remove("hidden");
      renderUploadQueue(queueItems, startMs, false);
    }
  }

  async function handleLoadSamples() {
    try {
      showToast("Đang nạp và lập chỉ mục 3 tài liệu mẫu Trạm Y tế...");
      const data = await api("/api/documents/load-samples", { method: "POST" });
      state.documents = data.documents || [];
      state.stationProfile = data.station_profile || state.stationProfile;
      state.stats = data.stats || state.stats;
      fillStationProfileForm();
      renderDocumentsTable();
      renderGlobalStatus();
      renderChatStream();
      showToast(data.message || "Đã nạp tài liệu mẫu thành công!", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleKbSearch(e) {
    e.preventDefault();
    const query = $("kb-search-input").value.trim();
    if (!query) return;
    const out = $("kb-search-results");
    out.innerHTML = `<div style="color: var(--text-muted); font-size: 13px;">Đang tra cứu...</div>`;
    try {
      const data = await api("/api/knowledge/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query, top_k: 5 }),
      });
      const chunks = data.chunks || [];
      const st = data.stats || {};
      if (!chunks.length) {
        out.innerHTML = `<div class="empty-state" style="padding: 16px;">Không tìm thấy đoạn tri thức khớp với từ khóa này.</div>`;
        return;
      }
      out.innerHTML = `
        <div style="font-size: 12.5px; color: var(--brand-700); font-weight: 600; margin-bottom: 8px;">
          Tìm thấy ${chunks.length} đoạn phù hợp nhất trong ${st.elapsed_ms}ms • Chỉ đọc ${st.retrieved_chunks}/${st.total_chunks} đoạn • Tiết kiệm ${st.token_saved_percent}% token
        </div>
        <div style="display: flex; flex-direction: column; gap: 8px;">
          ${chunks
            .map(
              (ch) => `
            <div class="citation-item">
              <div class="citation-meta">
                <span>${escapeHtml(ch.document_name)} — ${escapeHtml(ch.section_title)}</span>
                <span class="citation-loc">${escapeHtml(ch.location)} • Khớp ${(ch.relevance * 100).toFixed(0)}%</span>
              </div>
              <div style="white-space: pre-wrap; color: var(--text-secondary);">${escapeHtml(ch.content.slice(0, 420))}${ch.content.length > 420 ? "..." : ""}</div>
            </div>`
            )
            .join("")}
        </div>`;
    } catch (err) {
      out.innerHTML = "";
      showToast(err.message, "error");
    }
  }

  // ---------- Official Document Studio ----------

  function initDocumentTypeSelect() {
    const sel = $("draft-type");
    sel.innerHTML = Object.entries(state.documentTypes)
      .map(([key, meta]) => `<option value="${key}">${escapeHtml(meta.label)} (${escapeHtml(meta.code)})</option>`)
      .join("");
    const updateDesc = () => {
      const meta = state.documentTypes[sel.value];
      $("draft-type-desc").textContent = meta ? meta.description : "";
    };
    sel.addEventListener("change", updateDesc);
    updateDesc();
  }

  function renderDraftList() {
    const list = $("draft-list");
    if (!state.drafts.length) {
      list.innerHTML = `<div class="empty-state" style="padding: 14px 6px;">Chưa có bản thảo nào</div>`;
      return;
    }

    list.innerHTML = state.drafts
      .map(
        (d) => `
      <div class="draft-history-item ${state.activeDraft && state.activeDraft.id === d.id ? "active" : ""}" data-draft-id="${d.id}">
        <div style="min-width: 0; flex: 1;">
          <div style="font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${escapeHtml(d.title)}</div>
          <div style="font-size: 11.5px; color: var(--text-muted);">${escapeHtml(d.doc_number)} • ${escapeHtml((state.documentTypes[d.doc_type] || {}).label || d.doc_type)}</div>
        </div>
        <button class="btn btn-danger-ghost btn-sm" data-del-draft="${d.id}" type="button" title="Xóa">&times;</button>
      </div>`
      )
      .join("");

    list.querySelectorAll(".draft-history-item").forEach((el) => {
      el.addEventListener("click", (e) => {
        if (e.target.closest("[data-del-draft]")) return;
        const id = Number(el.dataset.draftId);
        state.activeDraft = state.drafts.find((d) => d.id === id) || null;
        $("draft-editor-panel").classList.add("hidden");
        renderDraftList();
        renderActiveDraftPreview();
      });
    });

    list.querySelectorAll("[data-del-draft]").forEach((btn) => {
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        const id = Number(btn.dataset.delDraft);
        try {
          const data = await api(`/api/drafts/${id}`, { method: "DELETE" });
          state.drafts = state.drafts.filter((d) => d.id !== id);
          if (state.activeDraft && state.activeDraft.id === id) {
            state.activeDraft = state.drafts[0] || null;
          }
          state.stats = data.stats || state.stats;
          renderDraftList();
          renderActiveDraftPreview();
          renderGlobalStatus();
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });
  }

  function renderActiveDraftPreview() {
    const draft = state.activeDraft;
    const preview = $("draft-a4-preview");
    const indicator = $("draft-verify-indicator");
    const editBtn = $("btn-toggle-edit-draft");
    const copyBtn = $("btn-copy-draft");
    const exportBtn = $("btn-export-docx");

    if (!draft) {
      indicator.innerHTML = "";
      editBtn.classList.add("hidden");
      copyBtn.classList.add("hidden");
      exportBtn.classList.add("hidden");
      preview.innerHTML = `
        <div class="empty-state" style="padding: 120px 24px; font-family: var(--font-sans);">
          <h2 style="font-size: 17px; color: var(--text-primary); margin: 0 0 8px;">Khung xem trước văn bản chuẩn Nghị định 30</h2>
          <p style="margin: 0; max-width: 440px; margin-inline: auto;">
            Chọn loại văn bản bên trái và mô tả yêu cầu. Hệ thống sẽ tự động lấy thông tin Trạm Y tế và đối chiếu Kho Kiến thức để soạn thảo hoàn chỉnh, sẵn sàng tải file Word (.docx).
          </p>
        </div>`;
      return;
    }

    editBtn.classList.remove("hidden");
    copyBtn.classList.remove("hidden");
    exportBtn.classList.remove("hidden");

    const isGreen = draft.verification === "green";
    const s = draft.structured || {};
    indicator.innerHTML = `
      <div class="verify-badge ${isGreen ? "green" : "yellow"}" style="background: ${isGreen ? "var(--green-bg)" : "var(--yellow-bg)"}; border: 1px solid ${isGreen ? "var(--green-border)" : "var(--yellow-border)"}; padding: 5px 11px; border-radius: 8px;">
        ${isGreen ? ICON_GREEN_TICK : ICON_YELLOW_TICK}
        <span>${isGreen ? "Dữ liệu đã khớp Kho Kiến thức (100%)" : "Cần kiểm tra lại các mục [...] trước khi ký"}</span>
      </div>`;

    const prof = state.stationProfile || {};
    const parentAgency = s.parent_agency || prof.parent_agency || "TRUNG TÂM Y TẾ HUYỆN";
    const stationName = s.station_name || prof.station_name || "TRẠM Y TẾ XÃ";
    const dateLine = s.date_line || ".........., ngày ... tháng ... năm 2026";
    const subtitle = s.subtitle || "";
    const headTitle = s.head_title || prof.head_title || "TRƯỞNG TRẠM";
    const headName = s.head_name || prof.head_name || "";
    const footerRecipients = Array.isArray(s.recipients_footer)
      ? s.recipients_footer
      : ["Như trên;", "Lưu: VT, TYT."];

    const titleBlock =
      draft.doc_type === "cong_van"
        ? `<div class="nd30-vv">${escapeHtml(draft.title)}</div>`
        : `<div class="nd30-title-center">${escapeHtml(draft.title)}</div>
           ${subtitle ? `<div class="nd30-subtitle-center">${escapeHtml(subtitle)}</div>` : ""}`;

    const recipientBlock = draft.recipient
      ? `<div class="nd30-recipient"><strong>Kính gửi:</strong> ${escapeHtml(draft.recipient)}</div>`
      : "";

    preview.innerHTML = `
      <div class="nd30-header">
        <div>
          <div class="nd30-parent">${escapeHtml(parentAgency)}</div>
          <div class="nd30-station">${escapeHtml(stationName)}</div>
          <div class="nd30-rule"></div>
          <div>${escapeHtml(draft.doc_number)}</div>
        </div>
        <div>
          <div class="nd30-qh">CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM</div>
          <div class="nd30-tn">Độc lập - Tự do - Hạnh phúc</div>
          <div class="nd30-rule-wide"></div>
          <div class="nd30-date">${escapeHtml(dateLine)}</div>
        </div>
      </div>

      ${titleBlock}
      ${recipientBlock}

      <div class="nd30-body">${renderMarkdown(draft.body_markdown)}</div>

      <div class="nd30-footer">
        <div>
          <div class="nd30-noinhan-title">Nơi nhận:</div>
          <div class="nd30-noinhan-list">
            ${footerRecipients.map((r) => `<div>- ${escapeHtml(String(r).replace(/^[-•]\s*/, ""))}</div>`).join("")}
          </div>
        </div>
        <div class="nd30-signature">
          <div class="nd30-sig-role">${escapeHtml(headTitle)}</div>
          <div class="nd30-sig-name">${escapeHtml(headName)}</div>
        </div>
      </div>
    `;
  }

  async function handleGenerateDraft(e) {
    e.preventDefault();
    if (state.isGeneratingDraft) return;
    const prompt = $("draft-prompt").value.trim();
    if (!prompt) return;

    state.isGeneratingDraft = true;
    const btn = $("btn-generate-draft");
    btn.disabled = true;
    btn.textContent = "Đang đối chiếu Kho Kiến thức & soạn văn bản...";

    try {
      const data = await api("/api/drafts/generate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          doc_type: $("draft-type").value,
          prompt,
          recipient: $("draft-recipient").value.trim(),
          doc_number: $("draft-number").value.trim(),
          extra_notes: $("draft-extra").value.trim(),
        }),
      });
      state.activeDraft = data.draft;
      state.drafts = data.drafts || [];
      state.stats = data.stats || state.stats;
      $("draft-editor-panel").classList.add("hidden");
      renderDraftList();
      renderActiveDraftPreview();
      renderGlobalStatus();
      showToast("Đã soạn xong văn bản chuẩn Nghị định 30!", "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      state.isGeneratingDraft = false;
      btn.disabled = false;
      btn.textContent = "Soạn thảo văn bản ngay";
    }
  }

  function openDraftEditor() {
    const d = state.activeDraft;
    if (!d) return;
    $("edit-draft-number").value = d.doc_number || "";
    $("edit-draft-recipient").value = d.recipient || "";
    $("edit-draft-title").value = d.title || "";
    $("edit-draft-body").value = d.body_markdown || "";
    $("draft-editor-panel").classList.toggle("hidden");
  }

  async function saveDraftEdits() {
    const d = state.activeDraft;
    if (!d) return;
    try {
      const data = await api(`/api/drafts/${d.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          doc_number: $("edit-draft-number").value.trim(),
          recipient: $("edit-draft-recipient").value.trim(),
          title: $("edit-draft-title").value.trim(),
          body_markdown: $("edit-draft-body").value,
        }),
      });
      state.activeDraft = data.draft;
      state.drafts = state.drafts.map((x) => (x.id === d.id ? data.draft : x));
      $("draft-editor-panel").classList.add("hidden");
      renderDraftList();
      renderActiveDraftPreview();
      showToast("Đã cập nhật bản thảo văn bản.", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ---------- Settings & Station Profile ----------

  function fillStationProfileForm() {
    const p = state.stationProfile || {};
    $("prof-parent-agency").value = p.parent_agency || "";
    $("prof-station-name").value = p.station_name || "";
    $("prof-station-code").value = p.station_code || "";
    $("prof-locality").value = p.locality || "";
    $("prof-phone").value = p.phone || "";
    $("prof-address").value = p.address || "";
    $("prof-head-title").value = p.head_title || "TRƯỞNG TRẠM";
    $("prof-head-name").value = p.head_name || "";
    $("prof-population").value = p.population_notes || "";
    $("prof-notes").value = p.special_notes || "";
  }

  function fillSettingsForm() {
    const s = state.settings || {};
    $("set-provider").value = s.provider || "gemini";
    $("set-gemini-model").value = s.gemini_model || "gemini-3.5-flash-lite";
    $("set-gemini-embed").value = s.gemini_embedding_model || "gemini-embedding-001";
    $("set-gemini-auto-route").checked = String(s.gemini_auto_route ?? "true").toLowerCase() === "true";
    $("set-chain-qa").value = s.gemini_qa_chain || "";
    $("set-chain-draft").value = s.gemini_draft_chain || "";
    $("set-chain-media").value = s.gemini_media_chain || "";
    $("set-chain-summary").value = s.gemini_summary_chain || "";
    $("set-converter-engine").value = s.converter_engine || "auto";
    $("set-marker-mode").value = s.marker_mode || "fast";
    $("set-marker-force-ocr").checked = String(s.marker_force_ocr ?? "false").toLowerCase() === "true";
    $("set-marker-use-llm").checked = String(s.marker_use_llm ?? "false").toLowerCase() === "true";
    $("set-embedding-mode").value = s.embedding_mode || "local";
    $("set-extract-embedded-images").checked = String(s.extract_embedded_images ?? "true").toLowerCase() === "true";
    $("set-auto-visual-rag").checked = String(s.auto_visual_rag ?? "true").toLowerCase() === "true";
    $("set-ingestion-ai-summary").checked = String(s.ingestion_ai_summary ?? "false").toLowerCase() === "true";
    $("set-enable-cache").checked = String(s.enable_qa_cache ?? "true").toLowerCase() === "true";
    $("set-openai-base").value = s.openai_base_url || "https://api.openai.com/v1";
    $("set-openai-model").value = s.openai_model || "gpt-4o-mini";
    $("set-openai-embed").value = s.openai_embedding_model || "text-embedding-3-small";
    $("set-top-k").value = s.top_k_chunks || "6";
    $("set-chunk-size").value = s.chunk_size || "1100";

    const ms = state.markerStatus || {};
    const pill = $("marker-status-pill");
    if (pill) {
      if (ms.available) {
        pill.className = "status-pill ready";
        pill.textContent = `Marker ${ms.version || ""} sẵn sàng`;
        pill.title = ms.message || "";
      } else {
        pill.className = "status-pill error";
        pill.textContent = "Chưa cài marker-pdf";
        pill.title = ms.message || "";
      }
    }

    $("gemini-key-status").textContent = s.gemini_api_key_configured
      ? `Đã lưu khóa: ${s.gemini_api_key_masked} (để trống ô trên nếu không muốn thay đổi)`
      : "Chưa cấu hình. Lấy API Key miễn phí tại aistudio.google.com";
    $("openai-key-status").textContent = s.openai_api_key_configured
      ? `Đã lưu khóa: ${s.openai_api_key_masked}`
      : "Chưa cấu hình (có thể để trống nếu chạy Ollama cục bộ tại http://localhost:11434/v1)";

    toggleProviderBoxes();
  }

  function toggleProviderBoxes() {
    const prov = $("set-provider").value;
    $("provider-gemini-box").classList.toggle("hidden", prov !== "gemini");
    $("provider-openai-box").classList.toggle("hidden", prov !== "openai");
    $("btn-discover-models").classList.toggle("hidden", prov !== "gemini");
  }

  function renderDailyUsage() {
    const usage = state.dailyUsage || { date: "", total_calls: 0, models: [] };
    const cache = state.cacheStats || { entries: 0, hits: 0 };
    const sub = $("usage-summary-subtitle");
    if (sub) {
      sub.textContent =
        `Ngày ${usage.date || "hôm nay"}: Tổng ${formatNumber(usage.total_calls)} lượt gọi API • ` +
        `Bộ nhớ đệm đã lưu ${formatNumber(cache.entries)} câu, tiết kiệm ${formatNumber(cache.hits)} lượt gọi miễn phí.`;
    }

    const wrap = $("daily-usage-table-wrap");
    if (!wrap) return;
    const models = usage.models || [];
    if (!models.length) {
      wrap.innerHTML = `<div class="empty-state" style="padding: 18px 8px;">Chưa phát sinh lượt gọi API nào trong ngày hôm nay.</div>`;
      return;
    }

    wrap.innerHTML = `
      <table class="data-table">
        <thead>
          <tr>
            <th>Model</th>
            <th>Nhà cung cấp</th>
            <th>Đã dùng hôm nay</th>
            <th>Hạn mức ngày (tham chiếu)</th>
            <th>Phân bổ tác vụ</th>
          </tr>
        </thead>
        <tbody>
          ${models
            .map((m) => {
              const limitText = m.rpd_limit ? `${formatNumber(m.rpd_limit)} lượt/ngày` : "Tùy gói";
              const pct = m.rpd_limit ? Math.min(100, Math.round((m.calls / m.rpd_limit) * 100)) : 0;
              const taskSummary = Object.entries(m.tasks || {})
                .map(([t, c]) => `${t}: ${c}`)
                .join(", ");
              return `
                <tr>
                  <td><strong>${escapeHtml(m.model)}</strong></td>
                  <td><span class="kind-pill">${escapeHtml(m.provider)}</span></td>
                  <td><strong>${formatNumber(m.calls)}</strong>${m.rpd_limit ? ` <span style="font-size:12px;color:var(--text-muted);">(${pct}%)</span>` : ""}</td>
                  <td>${limitText}</td>
                  <td style="font-size: 12.5px; color: var(--text-muted);">${escapeHtml(taskSummary || "—")}</td>
                </tr>`;
            })
            .join("")}
        </tbody>
      </table>`;
  }

  async function refreshDailyUsage() {
    try {
      const data = await api("/api/usage/daily");
      state.dailyUsage = data.daily_usage || state.dailyUsage;
      state.cacheStats = data.cache_stats || state.cacheStats;
      renderDailyUsage();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleSaveStationProfile(e) {
    e.preventDefault();
    try {
      const data = await api("/api/station-profile", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          parent_agency: $("prof-parent-agency").value,
          station_name: $("prof-station-name").value,
          station_code: $("prof-station-code").value,
          locality: $("prof-locality").value,
          phone: $("prof-phone").value,
          address: $("prof-address").value,
          head_title: $("prof-head-title").value,
          head_name: $("prof-head-name").value,
          population_notes: $("prof-population").value,
          special_notes: $("prof-notes").value,
        }),
      });
      state.stationProfile = data.station_profile;
      renderGlobalStatus();
      renderActiveDraftPreview();
      showToast("Đã lưu Hồ sơ Trạm Y tế!", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleSaveSettings(e) {
    e.preventDefault();
    try {
      const payload = {
        provider: $("set-provider").value,
        gemini_api_key: $("set-gemini-key").value.trim(),
        gemini_model: $("set-gemini-model").value.trim(),
        gemini_embedding_model: $("set-gemini-embed").value.trim(),
        gemini_auto_route: $("set-gemini-auto-route").checked ? "true" : "false",
        gemini_qa_chain: $("set-chain-qa").value.trim(),
        gemini_draft_chain: $("set-chain-draft").value.trim(),
        gemini_media_chain: $("set-chain-media").value.trim(),
        gemini_summary_chain: $("set-chain-summary").value.trim(),
        converter_engine: $("set-converter-engine").value,
        marker_mode: $("set-marker-mode").value,
        marker_force_ocr: $("set-marker-force-ocr").checked ? "true" : "false",
        marker_use_llm: $("set-marker-use-llm").checked ? "true" : "false",
        embedding_mode: $("set-embedding-mode").value,
        extract_embedded_images: $("set-extract-embedded-images").checked ? "true" : "false",
        auto_visual_rag: $("set-auto-visual-rag").checked ? "true" : "false",
        ingestion_ai_summary: $("set-ingestion-ai-summary").checked ? "true" : "false",
        enable_qa_cache: $("set-enable-cache").checked ? "true" : "false",
        openai_api_key: $("set-openai-key").value.trim(),
        openai_base_url: $("set-openai-base").value.trim(),
        openai_model: $("set-openai-model").value.trim(),
        openai_embedding_model: $("set-openai-embed").value.trim(),
        top_k_chunks: $("set-top-k").value,
        chunk_size: $("set-chunk-size").value,
      };
      const data = await api("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      state.settings = data.settings;
      if (data.daily_usage) state.dailyUsage = data.daily_usage;
      if (data.cache_stats) state.cacheStats = data.cache_stats;
      $("set-gemini-key").value = "";
      $("set-openai-key").value = "";
      fillSettingsForm();
      renderGlobalStatus();
      renderDailyUsage();
      showToast("Đã lưu cấu hình AI thành công!", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleDiscoverModels() {
    const box = $("discovered-models-box");
    const btn = $("btn-discover-models");
    btn.disabled = true;
    btn.textContent = "Đang quét model...";
    try {
      // Save key first if user just pasted it into the input box
      const freshKey = $("set-gemini-key").value.trim();
      if (freshKey) {
        await api("/api/settings", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ provider: "gemini", gemini_api_key: freshKey }),
        });
        $("set-gemini-key").value = "";
      }

      const data = await api("/api/settings/discover-models?apply_recommended=true", { method: "POST" });
      if (data.settings) {
        state.settings = data.settings;
        fillSettingsForm();
        renderGlobalStatus();
      }
      const genModels = data.generate_models || [];
      const embModels = data.embed_models || [];
      box.classList.remove("hidden");
      box.innerHTML = `
        <div style="font-weight: 600; color: var(--green-text); margin-bottom: 6px;">
          Đã quét thấy ${genModels.length} model tạo nội dung &amp; ${embModels.length} model vector từ tài khoản của bạn và tự động tối ưu chuỗi xoay vòng!
        </div>
        <div style="display: flex; flex-wrap: wrap; gap: 5px;">
          ${genModels
            .slice(0, 20)
            .map(
              (m) =>
                `<span style="background: var(--bg-surface); border: 1px solid var(--border-subtle); padding: 2px 7px; border-radius: 5px; font-size: 11.5px;">${escapeHtml(m.id)}${m.rpd_limit ? ` (${formatNumber(m.rpd_limit)}/ngày)` : ""}</span>`
            )
            .join("")}
        </div>`;
      showToast(`Đã quét & tự động cấu hình ${data.count} model khả dụng!`, "success");
    } catch (err) {
      box.classList.remove("hidden");
      box.innerHTML = `<span style="color: var(--danger-text);">${escapeHtml(err.message)}</span>`;
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "Quét Model từ API Key";
    }
  }

  async function handleClearCache() {
    try {
      const res = await api("/api/cache/clear", { method: "POST" });
      state.cacheStats = res.cache_stats || { entries: 0, hits: 0 };
      renderDailyUsage();
      showToast(res.message || "Đã xóa bộ nhớ đệm.", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function handleTestAiConnection() {
    const out = $("test-ai-result");
    out.textContent = "Đang kiểm tra kết nối tới mô hình AI...";
    out.style.color = "var(--text-muted)";
    try {
      const res = await api("/api/settings/test", { method: "POST" });
      if (res.daily_usage) {
        state.dailyUsage = res.daily_usage;
        renderDailyUsage();
      }
      out.textContent = res.message;
      out.style.color = res.ok ? "var(--green-text)" : "var(--danger-text)";
      showToast(res.ok ? "Kết nối AI thành công!" : "Chưa kết nối được AI.", res.ok ? "success" : "error");
    } catch (err) {
      out.textContent = err.message;
      out.style.color = "var(--danger-text)";
    }
  }

  // ---------- Event Wiring & Bootstrap ----------

  function bindEvents() {
    // Sidebar nav
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    $("btn-mobile-menu").addEventListener("click", () => {
      $("sidebar").classList.toggle("open");
    });

    $("btn-new-chat").addEventListener("click", () => {
      startNewChat();
      switchView("chat");
    });
    $("btn-chat-new").addEventListener("click", startNewChat);
    $("btn-mobile-new-chat").addEventListener("click", () => {
      startNewChat();
      switchView("chat");
    });

    $("btn-chat-load-samples").addEventListener("click", handleLoadSamples);
    $("btn-kb-load-samples").addEventListener("click", handleLoadSamples);

    // Chat form
    $("chat-form").addEventListener("submit", (e) => {
      e.preventDefault();
      submitChatQuestion();
    });
    $("chat-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        submitChatQuestion();
      }
    });

    // Knowledge upload zone
    const zone = $("upload-zone");
    const fileInput = $("file-input");
    zone.addEventListener("click", () => fileInput.click());
    zone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fileInput.click();
      }
    });
    fileInput.addEventListener("change", (e) => handleFileUpload(e.target.files));

    zone.addEventListener("dragover", (e) => {
      e.preventDefault();
      zone.classList.add("dragover");
    });
    zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
    zone.addEventListener("drop", (e) => {
      e.preventDefault();
      zone.classList.remove("dragover");
      handleFileUpload(e.dataTransfer.files);
    });

    $("kb-search-form").addEventListener("submit", handleKbSearch);

    $("btn-cancel-upload").addEventListener("click", () => {
      uploadCancelRequested = true;
      $("btn-cancel-upload").disabled = true;
      if (uploadAbortController) {
        uploadAbortController.abort();
      }
      showToast("Đã gửi yêu cầu dừng hàng đợi. Các tệp đã xong vẫn được lưu an toàn.", "info");
    });
    $("btn-close-upload-queue").addEventListener("click", () => {
      $("upload-queue-panel").classList.add("hidden");
    });

    // Modal close
    $("btn-close-modal").addEventListener("click", () => $("chunks-modal").classList.remove("open"));
    $("chunks-modal").addEventListener("click", (e) => {
      if (e.target.id === "chunks-modal") $("chunks-modal").classList.remove("open");
    });
    $("btn-close-md-modal").addEventListener("click", () => $("markdown-modal").classList.remove("open"));
    $("markdown-modal").addEventListener("click", (e) => {
      if (e.target.id === "markdown-modal") $("markdown-modal").classList.remove("open");
    });
    $("btn-md-toggle-view").addEventListener("click", toggleMarkdownEditMode);
    $("btn-md-save-reindex").addEventListener("click", saveMarkdownAndReindex);
    $("btn-md-download").addEventListener("click", () => {
      if (!state.activeMarkdownDocId) return;
      window.location.href = `/api/documents/${state.activeMarkdownDocId}/download-markdown`;
    });

    // Document studio
    $("draft-form").addEventListener("submit", handleGenerateDraft);
    $("btn-toggle-edit-draft").addEventListener("click", openDraftEditor);
    $("btn-cancel-edit-draft").addEventListener("click", () => $("draft-editor-panel").classList.add("hidden"));
    $("btn-save-edit-draft").addEventListener("click", saveDraftEdits);
    $("btn-copy-draft").addEventListener("click", async () => {
      const text = $("draft-a4-preview").innerText;
      try {
        await navigator.clipboard.writeText(text);
        showToast("Đã sao chép toàn bộ nội dung văn bản!", "success");
      } catch {
        showToast("Không thể sao chép tự động, hãy bôi đen và nhấn Ctrl+C.", "error");
      }
    });
    $("btn-export-docx").addEventListener("click", () => {
      if (!state.activeDraft) return;
      window.location.href = `/api/drafts/${state.activeDraft.id}/export-docx`;
    });

    // Settings
    const gotoSettingsBtn = $("btn-goto-settings-from-chat");
    if (gotoSettingsBtn) {
      gotoSettingsBtn.addEventListener("click", () => {
        switchView("settings");
        const keyInput = $("set-gemini-key");
        if (keyInput) keyInput.focus();
      });
    }
    $("set-provider").addEventListener("change", toggleProviderBoxes);
    $("station-form").addEventListener("submit", handleSaveStationProfile);
    $("settings-form").addEventListener("submit", handleSaveSettings);
    $("btn-discover-models").addEventListener("click", handleDiscoverModels);
    $("btn-test-ai").addEventListener("click", handleTestAiConnection);
    $("btn-clear-cache").addEventListener("click", handleClearCache);
    $("btn-refresh-usage").addEventListener("click", refreshDailyUsage);
  }

  async function bootstrap() {
    bindEvents();
    try {
      const data = await api("/api/bootstrap");
      state.stats = data.stats || {};
      state.settings = data.settings || {};
      state.stationProfile = data.station_profile || {};
      state.documentTypes = data.document_types || {};
      state.documents = data.documents || [];
      state.conversations = data.conversations || [];
      state.drafts = data.drafts || [];
      state.activeDraft = state.drafts[0] || null;
      state.dailyUsage = data.daily_usage || state.dailyUsage;
      state.cacheStats = data.cache_stats || state.cacheStats;
      state.markerStatus = data.marker_status || state.markerStatus;

      initDocumentTypeSelect();
      fillStationProfileForm();
      fillSettingsForm();
      renderGlobalStatus();
      renderDailyUsage();
      renderConversations();
      renderDocumentsTable();
      renderDraftList();
      renderActiveDraftPreview();
      renderChatStream();
    } catch (err) {
      showToast(`Lỗi tải hệ thống: ${err.message}`, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", bootstrap);
})();
