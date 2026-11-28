import { build } from "esbuild";
import { mkdir, copyFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
const target = new URL(
  "../control/src/main/resources/static/",
  import.meta.url,
);
await mkdir(target, { recursive: true });
await build({
  entryPoints: [fileURLToPath(new URL("src/app.js", import.meta.url))],
  bundle: true,
  format: "esm",
  target: "es2022",
  outfile: fileURLToPath(new URL("app.js", target)),
  legalComments: "external",
});
for (const file of ["index.html", "style.css", "favicon.svg"])
  await copyFile(
    new URL("src/" + file, import.meta.url),
    new URL(file, target),
  );
await mkdir(new URL("licenses/", target), { recursive: true });
for (const [name, file] of [
  ["dompurify", "LICENSE"],
  ["dompurify", "LICENSE-MPL"],
  ["marked", "LICENSE"],
  ["hash-wasm", "LICENSE"],
]) {
  await copyFile(
    new URL("node_modules/" + name + "/" + file, import.meta.url),
    new URL("licenses/" + name + "-" + file + ".txt", target),
  );
}
