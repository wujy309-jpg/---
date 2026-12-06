/* 往期与审计：按日冻结的账、审计流水、通知发件箱。
对应「往期」「审计」两个 tab。 */
import { esc } from "../../lib/dom.js";
import { ACTION_LABEL, CHANNEL_LABEL, OUTBOX_PILL, byText, num, outboxState, pill, when } from "./labels.js";


export function archiveTable(days, todayKey) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr><th>日期</th><th>交班人</th><th>交接项</th><th>未闭合</th><th>交接确认</th><th></th></tr></thead>" +
        "<tbody>" +
          days.map((d) => {
            const st = d.stats || {};
            const sheets = d.handovers || [];
            const last = sheets.length ? sheets[sheets.length - 1] : null;
            const isToday = d.dateKey === todayKey;
            return (
              "<tr>" +
                "<td>" + esc(d.date || d.dateKey) +
                  (isToday
                    ? ' <span class="a-pid">还在长</span>'
                    : ' <span class="muted">已定稿</span>') +
                "</td>" +
                "<td>" + (last && last.by
                  ? byText(last.by, last.byId) + " " + esc(d.clock || "")
                  : '<span class="muted">没有交接单</span>') + "</td>" +
                "<td>" + num(st.count) + " 项</td>" +
                "<td>" + num(st.open) + " 项</td>" +
                "<td>" + (st.confirmed
                  ? byText(st.confirmedBy, st.confirmedById) + " " + esc(st.confirmedAt || "")
                  : '<span class="muted">当时还没人确认</span>') + "</td>" +
                '<td><button type="button" class="btn sm" data-act="archive-open" data-day="' +
                  esc(d.dateKey) + '">打开这天的账</button></td>' +
              "</tr>"
            );
          }).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

export function auditTable(rows) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>说明</th></tr></thead>" +
        "<tbody>" +
          rows.map((row) => (
            "<tr>" +
              '<td class="num">' + esc(when(row.at)) + "</td>" +
              "<td>" + esc(row.actor || "—") + "</td>" +
              "<td>" + pill(ACTION_LABEL[row.action] || row.action || "—", "") + "</td>" +
              "<td>" + esc(row.target || "—") + "</td>" +
              '<td class="muted">' + (row.detail ? esc(row.detail) : "—") + "</td>" +
            "</tr>"
          )).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

export function outboxTable(rows) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense">' +
        "<thead><tr><th>时间</th><th>收件人</th><th>内容</th><th>状态</th><th>次数</th><th>失败原因</th><th class='a-th-actions'>操作</th></tr></thead>" +
        "<tbody>" +
          rows.map((row) => (
            "<tr>" +
              '<td class="num">' + esc(when(row.at)) + "</td>" +
              '<td class="a-clip">' + esc(row.to || "—") + "</td>" +
              "<td>" +
                "<b>" + esc(row.title || "") + "</b>" +
                (row.body ? '<div class="a-sub a-clip" title="' + esc(row.body) + '">' + esc(row.body) + "</div>" : "") +
                '<div class="a-sub">' + esc(row.kind || "") + (row.channel ? " · " + esc(CHANNEL_LABEL[row.channel] || row.channel) : "") + "</div>" +
              "</td>" +
              "<td>" + pill(outboxState(row), OUTBOX_PILL[row.status] || "") + "</td>" +
              '<td class="num">' + num(row.attempts) + "</td>" +
              '<td class="muted a-clip"' + (row.error ? ' title="' + esc(row.error) + '"' : '') + '>' + (row.error ? esc(row.error) : "—") + "</td>" +
              '<td class="actions">' +
                (row.status === "failed"
                  ? '<button type="button" class="btn sm ghost" data-act="outbox-retry" data-id="' + num(row.id) + '"' +
                    ' data-name="' + esc(row.to || "家属") + '">重发</button>'
                  : "") +
              "</td>" +
            "</tr>"
          )).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

