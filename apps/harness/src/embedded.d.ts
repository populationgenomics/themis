// A WebAssembly module imported `with { type: "file" }` is its path, which Bun embeds in a compiled executable.
declare module "*.wasm" {
  const path: string;
  export default path;
}

// A markdown file imported `with { type: "text" }` is its text.
declare module "*.md" {
  const text: string;
  export default text;
}
