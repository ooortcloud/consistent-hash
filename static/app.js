/**
 * 안정 해시(Consistent Hash) 4단계 독립 실습실 프론트엔드 컨트롤러.
 *
 * 각 탭(step1 ~ step4)은 독립된 백엔드 워크스페이스와 전용 기본값을 유지하며,
 * 카드 없는 타이포그래피·간격·SVG 시각화만으로 핵심 개념을 전달한다.
 */

const HASH_SPACE = 4294967296; // 2^32
const SVG_NS = "http://www.w3.org/2000/svg";

let currentStep = 1;
const workspaceStates = {};

/**
 * 공통 API 호출 헬퍼 함수.
 * @param {string} url 요청 경로
 * @param {RequestInit} options fetch 옵션
 * @returns {Promise<any>} 파싱된 JSON 응답
 */
async function apiFetch(url, options = {}) {
  // 1. JSON 헤더를 포함하여 HTTP 요청 전송
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });

  // 2. 오류 검증 및 JSON 응답 반환
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.detail || "요청 처리 중 오류가 발생했습니다.");
  }
  return data;
}

/**
 * 32비트 해시 좌표를 12시 기준 원형 SVG 좌표(x, y)로 변환한다.
 */
function hashToPoint(pos, cx, cy, radius) {
  const angle = (pos / HASH_SPACE) * 2 * Math.PI - Math.PI / 2;
  return {
    x: cx + radius * Math.cos(angle),
    y: cy + radius * Math.sin(angle),
  };
}

/**
 * SVG 요소를 생성하고 속성을 부여한다.
 */
function svgEl(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

/**
 * 두 좌표 사이를 시계 방향으로 잇는 SVG 원호 경로 문자열을 만든다.
 */
function buildClockwiseArcPath(startPos, endPos, cx, cy, radius) {
  const startPt = hashToPoint(startPos, cx, cy, radius);
  const endPt = hashToPoint(endPos, cx, cy, radius);
  const delta = (endPos - startPos + HASH_SPACE) % HASH_SPACE;
  const largeArc = delta > HASH_SPACE / 2 ? 1 : 0;
  return `M ${startPt.x} ${startPt.y} A ${radius} ${radius} 0 ${largeArc} 1 ${endPt.x} ${endPt.y}`;
}

/**
 * 노드 색상 매핑 딕셔너리를 생성한다.
 */
function buildColorMap(nodes) {
  const map = {};
  for (const node of nodes) {
    map[node.node_id] = node.color;
  }
  return map;
}

/**
 * 공용 원형 해시 링 기본 틀과 가상 노드 눈금을 렌더링한다.
 */
function drawBaseRing(svgId, state, options = {}) {
  const svg = document.getElementById(svgId);
  svg.innerHTML = "";
  if (!state) return null;

  const size = options.size || 460;
  const cx = size / 2;
  const cy = size / 2;
  const radius = options.radius || 170;
  const colorMap = buildColorMap(state.nodes);

  // 1. 기본 링 원 그리기
  svg.appendChild(
    svgEl("circle", {
      cx,
      cy,
      r: radius,
      fill: "none",
      stroke: "#24324b",
      "stroke-width": 4,
    }),
  );

  // 2. 강조 구간(Step 3 추가/삭제 영향 구간) 오버레이
  if (options.intervals && options.intervals.length > 0) {
    drawIntervalHighlights(
      svg,
      options.intervals,
      cx,
      cy,
      radius,
      options.intervalColor || "#10b981",
    );
  }

  // 3. 가상 노드 눈금 및 선택적 라벨 표시
  for (const vnode of state.vnodes) {
    const inner = hashToPoint(vnode.position, cx, cy, radius - 7);
    const outer = hashToPoint(vnode.position, cx, cy, radius + 7);
    const isDimmed =
      options.dimOtherVnodes &&
      options.focusNode &&
      vnode.node_id !== options.focusNode;

    svg.appendChild(
      svgEl("line", {
        x1: inner.x,
        y1: inner.y,
        x2: outer.x,
        y2: outer.y,
        stroke: colorMap[vnode.node_id] || "#cbd5e1",
        "stroke-width": options.showLabels ? 3 : 1.6,
        opacity: isDimmed ? 0.18 : 0.92,
      }),
    );

    if (options.showLabels) {
      const labelPt = hashToPoint(vnode.position, cx, cy, radius + 24);
      const txt = svgEl("text", {
        x: labelPt.x,
        y: labelPt.y + 3,
        fill: colorMap[vnode.node_id] || "#e2e8f0",
        "font-size": 10,
        "font-weight": 600,
        "text-anchor": "middle",
      });
      txt.textContent = vnode.label;
      svg.appendChild(txt);
    }
  }

  // 4. 링 중앙 요약 표시
  const centerTop = svgEl("text", {
    x: cx,
    y: cy - 4,
    fill: "#f1f5f9",
    "font-size": size < 360 ? 13 : 15,
    "font-weight": "bold",
    "text-anchor": "middle",
  });
  centerTop.textContent = `${state.stats.node_count} Nodes`;
  svg.appendChild(centerTop);

  const centerSub = svgEl("text", {
    x: cx,
    y: cy + 14,
    fill: "#94a3b8",
    "font-size": 11,
    "text-anchor": "middle",
  });
  centerSub.textContent = `${state.stats.total_vnodes} VNodes`;
  svg.appendChild(centerSub);

  return { svg, cx, cy, radius, colorMap };
}

/**
 * Step 3에서 추가/제거된 노드가 차지하거나 비워준 반시계 방향 인접 구간들을 링에 색칠한다.
 */
function drawIntervalHighlights(svg, intervals, cx, cy, radius, color) {
  for (const seg of intervals) {
    if (seg.start_pos === seg.end_pos) {
      svg.appendChild(
        svgEl("circle", {
          cx,
          cy,
          r: radius,
          fill: "none",
          stroke: color,
          "stroke-width": 7,
          opacity: 0.45,
        }),
      );
    } else {
      const d = buildClockwiseArcPath(
        seg.start_pos,
        seg.end_pos,
        cx,
        cy,
        radius,
      );
      svg.appendChild(
        svgEl("path", {
          d,
          fill: "none",
          stroke: color,
          "stroke-width": 7,
          opacity: 0.55,
        }),
      );
    }
  }
}

/**
 * 단계(1~4)를 전환하고 필요한 워크스페이스를 로드한다.
 */
async function switchStep(step) {
  // 1. 단계 번호 범위 보정 및 탭/패널 전환
  currentStep = Math.max(1, Math.min(4, step));
  document.querySelectorAll(".sim-tab").forEach((el) => {
    el.classList.toggle("active", Number(el.dataset.step) === currentStep);
  });
  document.querySelectorAll(".sim-view").forEach((el) => {
    el.classList.toggle("active", Number(el.dataset.step) === currentStep);
  });

  // 2. 하단 버튼 상태 갱신
  document.getElementById("btnPrev").disabled = currentStep === 1;
  document.getElementById("btnNext").disabled = currentStep === 4;
  document.getElementById("stepText").textContent = `Step ${currentStep} / 4`;

  // 3. 해당 단계 초기 데이터가 아직 없으면 서버에서 조회
  const wsName = `step${currentStep}`;
  if (!workspaceStates[wsName]) {
    workspaceStates[wsName] = await apiFetch(`/api/state?workspace=${wsName}`);
  }

  if (currentStep === 1) renderStep1();
  if (currentStep === 2) renderStep2();
  if (currentStep === 3) renderStep3();
  if (currentStep === 4) renderStep4();
}

/* ==================== STEP 1: 균등 분포 & 트레이드오프 ==================== */

/**
 * Step 1 화면(진단 지표, 막대 차트, 미니 링)을 렌더링한다.
 */
function renderStep1() {
  const state = workspaceStates.step1;
  if (!state) return;

  const { stats, nodes } = state;
  const status = stats.status;

  // 1. 핵심 진단 지표 및 서버 부하 영향 문구 갱신
  const cvEl = document.getElementById("s1Cv");
  cvEl.textContent = `${stats.cv_percent}%`;
  cvEl.className = `sim-kpi-value text-${status.level}`;

  document.getElementById("s1Stdev").textContent = `${stats.stdev_keys} keys`;
  document.getElementById("s1Mean").textContent =
    `${stats.mean_keys_per_node} keys`;
  document.getElementById("s1Diagnosis").innerHTML =
    `<strong class="text-${status.level}">[${status.title}]</strong> ${status.description}`;

  // 2. 물리 노드별 키 분포 막대 렌더링
  const barsEl = document.getElementById("s1Bars");
  barsEl.innerHTML = "";
  const maxCount = Math.max(
    1,
    ...nodes.map((n) => n.key_count),
    stats.mean_keys_per_node,
  );
  const meanPct = (stats.mean_keys_per_node / maxCount) * 100;

  for (const node of nodes) {
    const pct = (node.key_count / maxCount) * 100;
    const row = document.createElement("div");
    row.className = "sim-bar-row";
    row.innerHTML = `
      <span><span class="sim-dot" style="background:${node.color}"></span>${node.node_id}</span>
      <div class="sim-bar-track">
        <div class="sim-bar-fill" style="width:${pct}%; background:${node.color}"></div>
        <div class="sim-bar-mean" style="left:${meanPct}%"></div>
      </div>
      <span>${node.key_count.toLocaleString()} (${node.share_percent}%)</span>
      <span></span>
    `;
    barsEl.appendChild(row);
  }

  // 3. 미니 링 렌더링
  drawBaseRing("s1RingSvg", state, { size: 320, radius: 118 });
}

/**
 * Step 1 설정을 적용하고 분포를 재측정한다.
 */
async function applyStep1() {
  const nodeCount = Number(document.getElementById("s1Nodes").value);
  const vnodes = Number(document.getElementById("s1Vnodes").value);
  const keyCount = Number(document.getElementById("s1Keys").value);

  workspaceStates.step1 = await apiFetch("/api/reset?workspace=step1", {
    method: "POST",
    body: JSON.stringify({
      node_count: nodeCount,
      vnodes,
      initial_keys: keyCount,
    }),
  });
  renderStep1();
}

/**
 * Step 1 가상 노드 수(1~500) 트레이드오프 일괄 비교 벤치마크를 실행한다.
 */
async function runStep1Benchmark() {
  const nodeCount = Number(document.getElementById("s1Nodes").value);
  const keyCount = Math.max(
    500,
    Number(document.getElementById("s1Keys").value),
  );

  // 1. 백엔드 실시간 벤치마크 호출
  const res = await apiFetch("/api/benchmark/vnodes", {
    method: "POST",
    body: JSON.stringify({ node_count: nodeCount, key_count: keyCount }),
  });

  // 2. 결과 테이블 렌더링
  const tbody = document.getElementById("s1BenchBody");
  tbody.innerHTML = res.rows
    .map(
      (r) => `
      <tr>
        <td><strong>${r.vnodes}</strong></td>
        <td>${r.total_entries.toLocaleString()}</td>
        <td class="text-${r.status_level}"><strong>${r.cv_percent}%</strong></td>
        <td class="text-${r.status_level}">${r.status_title}</td>
        <td>${r.memory_kb} KB</td>
        <td>${r.avg_lookup_us} us</td>
      </tr>
    `,
    )
    .join("");
  document.getElementById("s1BenchSection").style.display = "flex";
}

/* ==================== STEP 2: 키 라우팅 및 탐색 ==================== */

let step2Trace = null;

/**
 * Step 2 링 및 추적 경로를 렌더링한다.
 */
function renderStep2() {
  const state = workspaceStates.step2;
  if (!state) return;

  // 1. 소수 가상 노드 라벨과 함께 링 그리기
  const ctx = drawBaseRing("s2RingSvg", state, {
    size: 460,
    radius: 162,
    showLabels: state.vnodes.length <= 32,
  });

  if (!ctx || !step2Trace) return;

  // 2. 활성 키 탐색 경로(노란 점 -> 시계 방향 호 -> 첫 가상 노드) 오버레이
  const arcRadius = ctx.radius - 20;
  const keyPt = hashToPoint(step2Trace.key_pos, ctx.cx, ctx.cy, arcRadius);
  const vnodePt = hashToPoint(step2Trace.vnode_pos, ctx.cx, ctx.cy, arcRadius);
  const delta =
    (step2Trace.vnode_pos - step2Trace.key_pos + HASH_SPACE) % HASH_SPACE;

  if (delta > 0) {
    ctx.svg.appendChild(
      svgEl("path", {
        d: buildClockwiseArcPath(
          step2Trace.key_pos,
          step2Trace.vnode_pos,
          ctx.cx,
          ctx.cy,
          arcRadius,
        ),
        fill: "none",
        stroke: "#f59e0b",
        "stroke-width": 3,
        "stroke-dasharray": "5 3",
      }),
    );
  }

  ctx.svg.appendChild(
    svgEl("circle", {
      cx: keyPt.x,
      cy: keyPt.y,
      r: 6,
      fill: "#f59e0b",
      stroke: "#0b1120",
      "stroke-width": 2,
    }),
  );
  ctx.svg.appendChild(
    svgEl("circle", {
      cx: vnodePt.x,
      cy: vnodePt.y,
      r: 7,
      fill: ctx.colorMap[step2Trace.node_id] || "#ffffff",
      stroke: "#ffffff",
      "stroke-width": 2,
    }),
  );
}

/**
 * Step 2 링 노드/가상 노드 구성을 재초기화한다.
 */
async function resetStep2() {
  const nodeCount = Number(document.getElementById("s2Nodes").value);
  const vnodes = Number(document.getElementById("s2Vnodes").value);
  step2Trace = null;
  workspaceStates.step2 = await apiFetch("/api/reset?workspace=step2", {
    method: "POST",
    body: JSON.stringify({ node_count: nodeCount, vnodes, initial_keys: 0 }),
  });
  renderStep2();
}

/**
 * Step 2 단일 키 시계 방향 라우팅을 조회한다.
 */
async function lookupStep2(key) {
  const trace = await apiFetch(
    `/api/keys/${encodeURIComponent(key)}?workspace=step2`,
  );
  step2Trace = trace;
  renderStep2();

  const wrapMsg = trace.wrapped_around
    ? ' <strong class="text-warn">(마지막 노드를 넘어 0 지점으로 순환 매핑됨)</strong>'
    : "";

  document.getElementById("s2TraceSteps").innerHTML = `
    <li><strong>키 좌표 변환:</strong> <code>${trace.key}</code> → 해시 좌표 <strong>${trace.key_pos.toLocaleString()}</strong> (${trace.key_angle_deg}°)</li>
    <li><strong>시계 방향 탐색:</strong> 가장 먼저 만난 가상 노드 <strong>${trace.vnode_label}</strong> (${trace.vnode_angle_deg}°)${wrapMsg}</li>
    <li><strong>최종 서버 결정:</strong> 물리 서버 <strong>${trace.node_id}</strong>에 데이터 배정</li>
  `;
  document.getElementById("s2RingCaption").textContent =
    `${trace.key} (${trace.key_angle_deg}°) → 시계 방향 첫 가상 노드 ${trace.vnode_label} (${trace.vnode_angle_deg}°) → ${trace.node_id}`;
}

/* ==================== STEP 3: 스케일 증감 & 자원 절감 ==================== */

let step3HighlightIntervals = [];
let step3IntervalColor = "#10b981";
let step3FocusNode = null;

/**
 * Step 3 화면(삭제 선택 드롭다운, 서버 목록, 링 구간 강조)을 렌더링한다.
 */
function renderStep3() {
  const state = workspaceStates.step3;
  if (!state) return;

  // 1. 삭제 대상 서버 드롭다운 옵션 갱신
  const selectEl = document.getElementById("s3DeleteSelect");
  selectEl.innerHTML = state.nodes
    .map(
      (n) =>
        `<option value="${n.node_id}">${n.node_id} (${n.key_count} keys)</option>`,
    )
    .join("");

  // 2. 서버별 키 분포 막대 및 행별 삭제 버튼 렌더링
  const barsEl = document.getElementById("s3NodeBars");
  barsEl.innerHTML = "";
  const maxCount = Math.max(
    1,
    ...state.nodes.map((n) => n.key_count),
    state.stats.mean_keys_per_node,
  );
  const meanPct = (state.stats.mean_keys_per_node / maxCount) * 100;

  for (const node of state.nodes) {
    const pct = (node.key_count / maxCount) * 100;
    const row = document.createElement("div");
    row.className = "sim-bar-row";
    row.innerHTML = `
      <span><span class="sim-dot" style="background:${node.color}"></span>${node.node_id}</span>
      <div class="sim-bar-track">
        <div class="sim-bar-fill" style="width:${pct}%; background:${node.color}"></div>
        <div class="sim-bar-mean" style="left:${meanPct}%"></div>
      </div>
      <span>${node.key_count.toLocaleString()} (${node.share_percent}%)</span>
      <button class="sim-btn sim-btn-danger sim-btn-sm" data-del="${node.node_id}">삭제</button>
    `;
    row.querySelector("[data-del]").addEventListener("click", () => {
      runStep3Scale("remove", node.node_id).catch((e) => alert(e.message));
    });
    barsEl.appendChild(row);
  }

  // 3. 영향 구간 강조와 함께 링 렌더링
  drawBaseRing("s3RingSvg", state, {
    size: 460,
    radius: 170,
    intervals: step3HighlightIntervals,
    intervalColor: step3IntervalColor,
    focusNode: step3FocusNode,
    dimOtherVnodes: Boolean(step3FocusNode),
  });
}

/**
 * Step 3에서 사용 가능한 다음 노드 ID를 생성한다.
 */
function nextStep3NodeId() {
  const existing = new Set(
    (workspaceStates.step3?.nodes || []).map((n) => n.node_id),
  );
  let idx = 1;
  while (existing.has(`node-${idx}`)) idx += 1;
  return `node-${idx}`;
}

/**
 * Step 3 서버 추가 또는 선택 서버 삭제를 실행하고 Modulo 대비 자원 절감량을 표시한다.
 */
async function runStep3Scale(action, selectedNodeId = null) {
  const state = workspaceStates.step3;
  if (action === "remove" && state.nodes.length <= 1) {
    alert("최소 1개의 물리 노드는 유지되어야 합니다.");
    return;
  }

  // 1. 변경 전 동일 키셋 기준 Modulo vs 안정 해시 비교 계산
  const targetNode =
    action === "remove"
      ? selectedNodeId || document.getElementById("s3DeleteSelect").value
      : null;
  const cmp = await apiFetch("/api/compare-modulo?workspace=step3", {
    method: "POST",
    body: JSON.stringify({ action, target_node: targetNode }),
  });

  // 2. 실제 서버 추가 또는 선택 서버 삭제 실행
  let titleText = "";
  if (action === "add") {
    const newId = nextStep3NodeId();
    workspaceStates.step3 = await apiFetch("/api/nodes?workspace=step3", {
      method: "POST",
      body: JSON.stringify({ node_id: newId }),
    });
    step3HighlightIntervals = workspaceStates.step3.highlight_intervals || [];
    step3IntervalColor = "#10b981";
    step3FocusNode = newId;
    titleText = `${newId} 추가 완료 (${cmp.node_count_before} → ${cmp.node_count_after} 서버)`;
    document.getElementById("s3RingCaption").textContent =
      `초록색으로 표시된 구간(새 서버 ${newId} 바로 앞쪽 구간)의 키만 새 서버로 이동하고, 나머지 구간의 키는 움직이지 않았습니다.`;
  } else {
    workspaceStates.step3 = await apiFetch(
      `/api/nodes/${encodeURIComponent(targetNode)}?workspace=step3`,
      {
        method: "DELETE",
      },
    );
    step3HighlightIntervals = workspaceStates.step3.highlight_intervals || [];
    step3IntervalColor = "#f59e0b";
    step3FocusNode = null;
    titleText = `${targetNode} 삭제 완료 (${cmp.node_count_before} → ${cmp.node_count_after} 서버)`;
    document.getElementById("s3RingCaption").textContent =
      `주황색으로 표시된 구간(삭제된 ${targetNode}가 담당하던 구간)의 키만 다음 시계 방향 서버로 안전하게 이관되었습니다.`;
  }

  // 3. Saved 자원 지표 및 비교 막대 갱신
  const mig = workspaceStates.step3.last_migration;
  const savedKeys = Math.max(0, cmp.modulo.moved_keys - mig.moved_keys);
  const savedPct = Math.max(
    0,
    cmp.modulo.rebalance_percent - mig.rebalance_percent,
  ).toFixed(2);
  const factorText =
    mig.moved_keys > 0
      ? `${(cmp.modulo.moved_keys / mig.moved_keys).toFixed(1)}배 적게 이동`
      : "이동 0건";

  document.getElementById("s3SavedKeys").textContent =
    `${savedKeys.toLocaleString()}개`;
  document.getElementById("s3SavedPct").textContent = `${savedPct}%p 절감`;
  document.getElementById("s3Factor").textContent = factorText;

  document.getElementById("s3CompareBars").innerHTML = `
    <div class="sim-kpi-desc"><strong>${titleText}</strong> — 전체 ${mig.total_keys_before.toLocaleString()}개 키 기준</div>
    <div class="sim-bar-row" style="grid-template-columns: 150px 1fr 130px;">
      <span>기존 Modulo (hash % N)</span>
      <div class="sim-bar-track"><div class="sim-bar-fill" style="width:${cmp.modulo.rebalance_percent}%; background:#ef4444"></div></div>
      <span>${cmp.modulo.moved_keys.toLocaleString()}개 (${cmp.modulo.rebalance_percent}%)</span>
    </div>
    <div class="sim-bar-row" style="grid-template-columns: 150px 1fr 130px;">
      <span>안정 해시 실제 이동</span>
      <div class="sim-bar-track"><div class="sim-bar-fill" style="width:${Math.max(2, mig.rebalance_percent)}%; background:#10b981"></div></div>
      <span>${mig.moved_keys.toLocaleString()}개 (${mig.rebalance_percent}%)</span>
    </div>
  `;

  renderStep3();
}

/**
 * Step 3 클러스터를 사용자 입력 변수로 초기화한다.
 */
async function resetStep3() {
  step3HighlightIntervals = [];
  step3FocusNode = null;
  workspaceStates.step3 = await apiFetch("/api/reset?workspace=step3", {
    method: "POST",
    body: JSON.stringify({
      node_count: Number(document.getElementById("s3Nodes").value),
      vnodes: Number(document.getElementById("s3Vnodes").value),
      initial_keys: Number(document.getElementById("s3Keys").value),
    }),
  });
  renderStep3();
}

/* ==================== STEP 4: 핫스팟 키 완화 ==================== */

let step4PutResult = null;

/**
 * Step 4 링(모든 분할 샤드 동시 오버레이) 및 전체 샤드 매핑 테이블을 렌더링한다.
 */
function renderStep4() {
  const state = workspaceStates.step4;
  if (!state) return;

  // 1. 기본 해시 링 그리기
  const ctx = drawBaseRing("s4RingSvg", state, { size: 460, radius: 170 });
  if (!ctx || !step4PutResult) return;

  // 2. 모든 분할 샤드(#0 ~ #k-1)의 키 위치, 원호, 라벨을 동시에 링에 그리기
  const arcRadius = ctx.radius - 20;
  for (const shard of step4PutResult.shards) {
    const targetColor = ctx.colorMap[shard.node_id] || "#f59e0b";
    const keyPt = hashToPoint(shard.key_pos, ctx.cx, ctx.cy, arcRadius);
    const vnodePt = hashToPoint(shard.vnode_pos, ctx.cx, ctx.cy, arcRadius);
    const labelPt = hashToPoint(shard.key_pos, ctx.cx, ctx.cy, arcRadius - 18);
    const delta = (shard.vnode_pos - shard.key_pos + HASH_SPACE) % HASH_SPACE;

    if (delta > 0) {
      ctx.svg.appendChild(
        svgEl("path", {
          d: buildClockwiseArcPath(
            shard.key_pos,
            shard.vnode_pos,
            ctx.cx,
            ctx.cy,
            arcRadius,
          ),
          fill: "none",
          stroke: targetColor,
          "stroke-width": 2.2,
          "stroke-dasharray": "4 3",
          opacity: 0.9,
        }),
      );
    }

    ctx.svg.appendChild(
      svgEl("circle", {
        cx: keyPt.x,
        cy: keyPt.y,
        r: 5,
        fill: "#f59e0b",
        stroke: "#0b1120",
        "stroke-width": 1.5,
      }),
    );
    ctx.svg.appendChild(
      svgEl("circle", {
        cx: vnodePt.x,
        cy: vnodePt.y,
        r: 5.5,
        fill: targetColor,
        stroke: "#ffffff",
        "stroke-width": 1.5,
      }),
    );

    const shortTag = shard.shard_key.includes("#")
      ? `#${shard.shard_key.split("#").pop()}`
      : "단일";
    const txt = svgEl("text", {
      x: labelPt.x,
      y: labelPt.y + 3,
      fill: "#fbbf24",
      "font-size": 10,
      "font-weight": 700,
      "text-anchor": "middle",
    });
    txt.textContent = shortTag;
    ctx.svg.appendChild(txt);
  }
}

/**
 * Step 4 핫스팟 키 및 Salting 설정을 적용해 모든 샤드 분포를 표시한다.
 */
async function applyStep4() {
  const nodeCount = Number(document.getElementById("s4Nodes").value);
  const vnodes = Number(document.getElementById("s4Vnodes").value);
  const key = document.getElementById("s4Key").value.trim();
  const saltSplits = Number(document.getElementById("s4Salts").value);

  if (!key) {
    alert("핫스팟 키 이름을 입력하세요.");
    return;
  }

  // 1. 설정된 물리 노드/가상 노드 환경으로 Step 4 워크스페이스 초기화
  await apiFetch("/api/reset?workspace=step4", {
    method: "POST",
    body: JSON.stringify({ node_count: nodeCount, vnodes, initial_keys: 0 }),
  });

  // 2. 핫스팟 키 저장 및 전체 샤드 매핑 결과 수신
  const res = await apiFetch("/api/keys?workspace=step4", {
    method: "POST",
    body: JSON.stringify({
      key,
      value: "hot-payload",
      salt_splits: saltSplits,
    }),
  });
  workspaceStates.step4 = res;
  step4PutResult = res.put_result;

  // 3. 서버별 샤드 분산 요약 및 막대 차트 렌더링
  const hitCounts = step4PutResult.node_hit_counts;
  const totalNodes = res.nodes.length;
  const spreadNodes = step4PutResult.unique_nodes.length;
  document.getElementById("s4Summary").innerHTML =
    `총 <strong>${saltSplits}개</strong> 샤드가 전체 ${totalNodes}대 서버 중 <strong class="${spreadNodes > 1 ? "text-good" : "text-danger"}">${spreadNodes}대 서버</strong>에 분산되었습니다.`;

  const barsEl = document.getElementById("s4NodeBars");
  barsEl.innerHTML = "";
  for (const node of res.nodes) {
    const hits = hitCounts[node.node_id] || 0;
    const pct = (hits / saltSplits) * 100;
    const row = document.createElement("div");
    row.className = "sim-bar-row";
    row.innerHTML = `
      <span><span class="sim-dot" style="background:${node.color}"></span>${node.node_id}</span>
      <div class="sim-bar-track"><div class="sim-bar-fill" style="width:${pct}%; background:${node.color}"></div></div>
      <span>${hits} / ${saltSplits} 샤드</span>
      <span></span>
    `;
    barsEl.appendChild(row);
  }

  // 4. 생성된 전체 샤드 매핑 표 렌더링 (마지막 샤드만이 아닌 전체 목록)
  const colorMap = buildColorMap(res.nodes);
  document.getElementById("s4ShardTable").innerHTML = step4PutResult.shards
    .map(
      (s) => `
      <tr>
        <td><code>${s.shard_key}</code></td>
        <td>${s.key_angle_deg}°</td>
        <td>${s.vnode_label} (${s.vnode_angle_deg}°)</td>
        <td><span class="sim-dot" style="background:${colorMap[s.node_id]}"></span><strong>${s.node_id}</strong></td>
      </tr>
    `,
    )
    .join("");

  renderStep4();
}

/**
 * 전체 UI 이벤트를 바인딩하고 Step 1을 초기화한다.
 */
async function initSimulator() {
  // 1. 공통 상단 탭 및 하단 이전/다음 버튼 연결
  document.querySelectorAll(".sim-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchStep(Number(btn.dataset.step)));
  });
  document
    .getElementById("btnPrev")
    .addEventListener("click", () => switchStep(currentStep - 1));
  document
    .getElementById("btnNext")
    .addEventListener("click", () => switchStep(currentStep + 1));

  // 2. Step 1 이벤트 연결
  document
    .getElementById("btnS1Apply")
    .addEventListener("click", () =>
      applyStep1().catch((e) => alert(e.message)),
    );
  document
    .getElementById("btnS1Bench")
    .addEventListener("click", () =>
      runStep1Benchmark().catch((e) => alert(e.message)),
    );

  // 3. Step 2 이벤트 연결
  document
    .getElementById("btnS2Reset")
    .addEventListener("click", () =>
      resetStep2().catch((e) => alert(e.message)),
    );
  document.getElementById("btnS2Lookup").addEventListener("click", () => {
    const key = document.getElementById("s2Key").value.trim();
    if (key) lookupStep2(key).catch((e) => alert(e.message));
  });
  document.getElementById("btnS2Random").addEventListener("click", () => {
    const key = `req:${Math.floor(1000 + Math.random() * 9000)}`;
    document.getElementById("s2Key").value = key;
    lookupStep2(key).catch((e) => alert(e.message));
  });

  // 4. Step 3 이벤트 연결
  document
    .getElementById("btnS3Reset")
    .addEventListener("click", () =>
      resetStep3().catch((e) => alert(e.message)),
    );
  document
    .getElementById("btnS3Add")
    .addEventListener("click", () =>
      runStep3Scale("add").catch((e) => alert(e.message)),
    );
  document
    .getElementById("btnS3Delete")
    .addEventListener("click", () =>
      runStep3Scale("remove").catch((e) => alert(e.message)),
    );

  // 5. Step 4 이벤트 연결
  document
    .getElementById("btnS4Apply")
    .addEventListener("click", () =>
      applyStep4().catch((e) => alert(e.message)),
    );

  // 6. Step 1 초기 로드 및 Step 4 기본 실행 결과 선행 준비
  await switchStep(1);
}

window.addEventListener("DOMContentLoaded", initSimulator);
