/* 名册相关：楼层/班组/床位/员工/老人的表格与表单字段。
对应院长端的「名册」「老人档案」「员工」三个 tab。 */
import { esc } from "../../lib/dom.js";
import { ROLE_LABEL, ROLE_PILL, dash, helpText, nextId, num, optionalMark, pill, when } from "./labels.js";


export function bedTable(beds) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr>" +
          "<th>床位</th><th>房间</th><th>楼层</th><th>班组</th><th>当前老人</th><th class='a-th-actions'>操作</th>" +
        "</tr></thead>" +
        "<tbody>" +
          beds.map((b) => (
            "<tr>" +
              '<td class="a-key">' + esc(b.code) + " 床</td>" +
              "<td>" + dash(b.room) + "</td>" +
              "<td>" + (b.floor_name ? esc(b.floor_name) : '<span class="muted">未分配</span>') + "</td>" +
              "<td>" + (b.team_name ? esc(b.team_name) : '<span class="muted">未分配</span>') + "</td>" +
              "<td>" + (b.resident_name ? esc(b.resident_name) : '<span class="muted">空床</span>') + "</td>" +
              '<td class="actions">' +
                '<button type="button" class="btn sm ghost" data-act="bed-edit" data-id="' + num(b.id) + '">编辑</button>' +
                '<button type="button" class="btn sm danger" data-act="bed-del" data-id="' + num(b.id) + '"' +
                  ' data-name="' + esc(b.code + " 床") + '">停用</button>' +
              "</td>" +
            "</tr>"
          )).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

export function staffTable(staff) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr>" +
          "<th>姓名</th><th>账号</th><th>工号</th><th>角色</th><th>班组</th><th>电话</th><th>最近登录</th><th class='a-th-actions'>操作</th>" +
        "</tr></thead>" +
        "<tbody>" +
          staff.map((s) => (
            "<tr>" +
              "<td><b>" + esc(s.display_name) + "</b>" +
                (s.title && s.title !== (ROLE_LABEL[s.role] || "") ? '<div class="a-sub">' + esc(s.title) + "</div>" : "") + "</td>" +
              '<td class="a-mono">' + esc(s.username) + "</td>" +
              (s.staff_no ? '<td class="a-mono">' + esc(s.staff_no) + "</td>" : '<td><span class="muted">没填</span></td>') +
              "<td>" + pill(ROLE_LABEL[s.role] || s.role || "—", ROLE_PILL[s.role] || "") + "</td>" +
              "<td>" + (s.team_name ? esc(s.team_name) : '<span class="muted">未分组</span>') + "</td>" +
              '<td class="num">' + dash(s.phone) + "</td>" +
              '<td class="num">' + esc(when(s.last_login_at)) + "</td>" +
              '<td class="actions">' +
                '<button type="button" class="btn sm ghost" data-act="staff-edit" data-id="' + num(s.id) + '">编辑</button>' +
                '<button type="button" class="btn sm danger" data-act="staff-off" data-id="' + num(s.id) + '"' +
                  ' data-name="' + esc(s.display_name) + '">停用</button>' +
              "</td>" +
            "</tr>"
          )).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

export function residentTable(residents) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr>" +
          "<th>床位</th><th>姓名 / 备注</th><th>性别</th><th>年龄</th><th>标签</th><th>探视</th><th>入院</th><th class='a-th-actions'>操作</th>" +
        "</tr></thead>" +
        "<tbody>" +
          residents.map((r) => (
            "<tr>" +
              '<td class="a-key">' + (r.bed_code ? esc(r.bed_code) + " 床" : '<span class="pill amber">未分床</span>') + "</td>" +
              "<td>" +
                "<b>" + esc(r.name) + "</b>" +
                (r.note ? '<div class="a-sub a-clip" title="' + esc(r.note) + '">' + esc(r.note) + "</div>" : "") +
              "</td>" +
              "<td>" + dash(r.gender) + "</td>" +
              '<td class="num">' + dash(r.age) + "</td>" +
              "<td>" + (r.tag ? '<span class="pill">' + esc(r.tag) + "</span>" : '<span class="muted">—</span>') + "</td>" +
              "<td>" + dash(r.visit_slot) + "</td>" +
              '<td class="num">' + dash(r.admission_date) + "</td>" +
              '<td class="actions">' +
                '<button type="button" class="btn sm ghost" data-act="resident-edit" data-id="' + num(r.id) + '">编辑</button>' +
                '<button type="button" class="btn sm danger" data-act="resident-discharge" data-id="' + num(r.id) + '"' +
                  ' data-name="' + esc(r.name) + '">转出</button>' +
              "</td>" +
            "</tr>"
          )).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

export function textField(label, name, value, opts) {
  const o = opts || {};
  const id = nextId();
  const attrs = [
    'id="' + id + '"',
    'name="' + esc(name) + '"',
    'type="' + esc(o.type || "text") + '"',
    'value="' + esc(value == null ? "" : value) + '"',
    'autocomplete="' + esc(o.autocomplete || "off") + '"',
  ];
  if (o.placeholder) attrs.push('placeholder="' + esc(o.placeholder) + '"');
  if (o.maxlength) attrs.push('maxlength="' + Number(o.maxlength) + '"');
  if (o.min !== undefined) attrs.push('min="' + esc(o.min) + '"');
  if (o.max !== undefined) attrs.push('max="' + esc(o.max) + '"');
  if (o.inputmode) attrs.push('inputmode="' + esc(o.inputmode) + '"');
  if (o.required) attrs.push("required");
  return (
    '<div class="field">' +
      '<label for="' + id + '">' + esc(label) + optionalMark(o) + "</label>" +
      "<input " + attrs.join(" ") + ">" +
      helpText(o) +
    "</div>"
  );
}

export function selectField(label, name, options, value, opts) {
  const o = opts || {};
  const id = nextId();
  const current = value == null ? "" : String(value);
  const body = options.map((item) => {
    const optionValue = item.value == null ? "" : String(item.value);
    return (
      '<option value="' + esc(optionValue) + '"' +
        (optionValue === current ? " selected" : "") +
        (item.disabled ? " disabled" : "") + ">" +
        esc(item.label) +
      "</option>"
    );
  }).join("");
  return (
    '<div class="field">' +
      '<label for="' + id + '">' + esc(label) + optionalMark(o) + "</label>" +
      '<select id="' + id + '" name="' + esc(name) + '">' + body + "</select>" +
      helpText(o) +
    "</div>"
  );
}

export function areaField(label, name, value, opts) {
  const o = opts || {};
  const id = nextId();
  return (
    '<div class="field">' +
      '<label for="' + id + '">' + esc(label) + optionalMark(o) + "</label>" +
      '<textarea id="' + id + '" name="' + esc(name) + '"' +
        (o.maxlength ? ' maxlength="' + Number(o.maxlength) + '"' : "") +
        (o.rows ? ' rows="' + Number(o.rows) + '"' : "") +
        (o.placeholder ? ' placeholder="' + esc(o.placeholder) + '"' : "") + ">" +
        esc(value || "") +
      "</textarea>" +
      helpText(o) +
    "</div>"
  );
}

export function genderChoices(current) {
  const options = [
    { value: "", label: "未填写" },
    { value: "男", label: "男" },
    { value: "女", label: "女" },
  ];
  if (current && current !== "男" && current !== "女") {
    options.push({ value: current, label: current });
  }
  return options;
}

export function floorOptions(floors, value) {
  const current = value == null ? "" : String(value);
  return '<option value=""' + (current === "" ? " selected" : "") + ">未分楼层</option>" +
    floors.map((f) => (
      '<option value="' + num(f.id) + '"' + (String(f.id) === current ? " selected" : "") + ">" + esc(f.name) + "</option>"
    )).join("");
}

