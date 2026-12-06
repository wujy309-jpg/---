/* 家属与设备：家属卡片、绑定行、床边设备表。对应「家属与设备」tab。 */
import { esc } from "../../lib/dom.js";
import { num, pill, when } from "./labels.js";


export function famCard(r, links) {
  return (
    '<div class="a-fam">' +
      '<div class="a-fam-hd">' +
        "<b>" + esc(r.name) + "</b>" +
        '<span class="a-fam-bed">' + (r.bed_code ? esc(r.bed_code) + " 床" : "未分床") + "</span>" +
        (r.bed_code
          ? '<div class="a-fam-acts">' +
              '<button type="button" class="btn sm" data-act="family-code" data-resident="' + num(r.id) + '"' +
                ' data-name="' + esc(r.name) + '" title="生成 5 分钟有效的家属绑定码">扫码绑定</button>' +
              '<button type="button" class="btn sm ghost" data-act="family-invite" data-resident="' + num(r.id) + '"' +
                ' data-name="' + esc(r.name) + '">生成邀请</button>' +
            "</div>"
          : '<span class="a-fam-note" title="家属端按床位进入，没有床位链接打不开">先分床才能邀请</span>') +
      "</div>" +
      '<div class="a-fam-body">' +
        (!r.bed_code ? '<div class="a-fam-empty">这位老人还没分床，家属端暂时打不开；先在「老人档案」分配一张床。</div>' : "") +
        (links.length
          ? links.map((f) => famLinkRow(f, !!r.bed_code)).join("")
          : (r.bed_code
            ? '<div class="a-fam-empty">还没有家属绑定 —— 点「扫码绑定」让家属现场扫（5 分钟有效），或点「生成邀请」发一条 7 天有效的链接。</div>'
            : "")) +
      "</div>" +
    "</div>"
  );
}

function famLinkRow(f, canInvite) {
  const joined = !!f.joined_at;
  return (
    '<div class="a-link">' +
      '<div class="a-link-main">' +
        "<b>" + esc(f.name) + "</b>" +
        (f.relation ? pill(f.relation, "clay") : "") +
        (f.phone ? '<span class="a-phone">' + esc(f.phone) + "</span>" : "") +
      "</div>" +
      '<div class="a-link-state">' +
        (joined ? pill("已加入", "green") : pill("待加入", "amber")) +
        "<span>" + (joined ? "加入于 " + esc(when(f.joined_at)) : "邀请有效至 " + esc(when(f.invite_expires_at))) + "</span>" +
        (joined
          ? '<span class="a-receipt ' + (f.confirmed_at ? "ok" : f.viewed_at ? "seen" : "none") + '">' +
              (f.confirmed_at
                ? "已确认 · " + esc(when(f.confirmed_at)) + "（" + num(f.confirmed_items) + " 条）"
                : f.viewed_at
                  ? "看过 · " + esc(when(f.viewed_at)) + " · 未确认"
                  : "还没打开过") +
            "</span>"
          : "") +
      "</div>" +
      '<div class="a-link-act">' +
        (canInvite
          ? '<button type="button" class="btn sm ghost" data-act="family-reissue" data-id="' + num(f.id) + '"' +
            ' data-name="' + esc(f.name) + '">重新生成</button>'
          : "") +
        '<button type="button" class="btn sm danger" data-act="family-revoke" data-id="' + num(f.id) + '"' +
          ' data-name="' + esc(f.name) + '">解除</button>' +
      "</div>" +
    "</div>"
  );
}

export function kioskTable(kiosks) {
  return (
    '<div class="table-wrap">' +
      '<table class="tbl a-dense a-kiosk">' +
        "<thead><tr>" +
          "<th>床位</th><th>老人</th><th>设备</th><th>状态</th><th class='a-th-actions'>操作</th>" +
        "</tr></thead>" +
        "<tbody>" +
          kiosks.map((k) => {
            const paired = !!k.paired_at;
            const pending = !paired && !!k.pair_code;
            return (
              "<tr>" +
                '<td class="a-key">' + (k.bed_code ? esc(k.bed_code) + " 床" : '<span class="muted">床位已停用</span>') + "</td>" +
                "<td>" + (k.resident_name ? esc(k.resident_name) : '<span class="muted">空床</span>') + "</td>" +
                "<td>" + esc(k.name || "床边设备") + "</td>" +
                "<td>" +
                  (paired
                    ? pill("已配对", "green") + '<div class="a-sub">' + esc(when(k.paired_at)) + "</div>"
                    : (pending
                      ? pill("待配对", "amber") + '<div class="a-sub">配对码 <span class="code">' + esc(k.pair_code) + "</span> · 至 " + esc(when(k.pair_expires_at)) + "</div>"
                      : pill("未配对", ""))) +
                "</td>" +
                '<td class="actions">' +
                  '<button type="button" class="btn sm danger" data-act="kiosk-del" data-id="' + num(k.id) + '"' +
                    ' data-name="' + esc(k.bed_code ? k.bed_code + " 床" : "这台设备") + '">解除</button>' +
                "</td>" +
              "</tr>"
            );
          }).join("") +
        "</tbody>" +
      "</table>" +
    "</div>"
  );
}

