// The package's `browser` field names its UMD build, which a bundler picks for a bare `igv`; its ES
// module build has the same default export and no declarations of its own.
declare module "igv/dist/igv.esm.js" {
  import igv from "igv";

  export default igv;
}
