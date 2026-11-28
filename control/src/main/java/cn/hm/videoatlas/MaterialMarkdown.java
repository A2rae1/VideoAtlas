package cn.hm.videoatlas;

import java.util.*;

final class MaterialMarkdown {
  private MaterialMarkdown() {}

  @SuppressWarnings("unchecked")
  static String render(Map<String, Object> body) {
    var text =
        new StringBuilder(
            String.valueOf(body.getOrDefault("markdown", body.getOrDefault("answer", ""))));
    if (!(body.get("markdown") instanceof String)
        && body.get("supplementary") instanceof String extra
        && !extra.isBlank()) text.append("\n\n## 补充解释\n\n").append(extra);
    if (body.get("questions") instanceof List<?> questions && !questions.isEmpty()) {
      text.append("\n\n## 自测与参考解析\n");
      int i = 0;
      for (Object raw : questions) {
        var question = (Map<String, Object>) raw;
        text.append("\n### ")
            .append(++i)
            .append(". ")
            .append(question.get("question"))
            .append("\n\n")
            .append(question.get("answer"))
            .append("\n");
      }
    }
    appendCitations(text, body.get("citations"));
    if (body.get("chapters") instanceof List<?> chapters) {
      text.append("\n\n## 分段来源\n");
      for (Object raw : chapters) {
        var chapter = (Map<String, Object>) raw;
        text.append("\n### ").append(chapter.get("title")).append("\n");
        appendCitations(text, chapter.get("citations"));
      }
    }
    return text.toString();
  }

  private static void appendCitations(StringBuilder text, Object raw) {
    if (!(raw instanceof List<?> citations) || citations.isEmpty()) return;
    text.append("\n\n#### 来源\n");
    int i = 0;
    for (Object item : citations) {
      var c = (Map<?, ?>) item;
      text.append("\n")
          .append(++i)
          .append(". ")
          .append(c.get("asset_name"))
          .append(" · 资料版本 ")
          .append(c.get("revision"));
      if (c.get("page") != null) text.append(" · 第").append(c.get("page")).append("页");
      else text.append(" · ").append(c.get("start_ms")).append("ms");
      text.append(" · ")
          .append(c.get("span_id"))
          .append("\n   > ")
          .append(String.valueOf(c.get("quote")).replace("\n", "\n   > "))
          .append("\n");
    }
  }
}
