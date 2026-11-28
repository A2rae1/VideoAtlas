package cn.hm.videoatlas;

import static org.junit.jupiter.api.Assertions.*;

import java.util.*;
import org.junit.jupiter.api.Test;

class MaterialMarkdownTest {
  @Test
  void exportRetainsQuizAndRevisionCoordinatesWithoutDuplicatingChapters() {
    var citation =
        Map.<String, Object>of(
            "asset_name", "课程.pdf", "revision", 3, "page", 2, "span_id", "s1", "quote", "原文依据");
    String exported =
        MaterialMarkdown.render(
            Map.of(
                "markdown",
                "已编辑的正文与分段内容",
                "supplementary",
                "已在正文内",
                "questions",
                List.of(Map.of("question", "失败如何处理？", "answer", "应当回滚")),
                "citations",
                List.of(citation),
                "chapters",
                List.of(
                    Map.of("title", "第二章", "markdown", "不重复追加", "citations", List.of(citation)))));
    assertTrue(exported.contains("失败如何处理？"));
    assertTrue(exported.contains("应当回滚"));
    assertTrue(exported.contains("资料版本 3 · 第2页 · s1"));
    assertFalse(exported.contains("不重复追加"));
    assertFalse(exported.contains("已在正文内"));
  }
}
