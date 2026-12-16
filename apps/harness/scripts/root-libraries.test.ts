import { expect, test } from "bun:test";
import { librariesIn } from "./root-libraries";

test("the libraries of an executable are the paths that ldd resolved and the program interpreter", () => {
  const printed = [
    "\tlinux-vdso.so.1 (0x00007ffd3a9f2000)",
    "\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x00007f1c2a400000)",
    "\tlibm.so.6 => /lib/x86_64-linux-gnu/libm.so.6 (0x00007f1c2a31b000)",
    "\t/lib64/ld-linux-x86-64.so.2 (0x00007f1c2a7c4000)",
    "",
  ].join("\n");

  expect(librariesIn(printed)).toEqual([
    "/lib/x86_64-linux-gnu/libc.so.6",
    "/lib/x86_64-linux-gnu/libm.so.6",
    "/lib64/ld-linux-x86-64.so.2",
  ]);
});

test("a library that ldd did not find is an error that names it", () => {
  const printed = "\tlibatomic.so.1 => not found\n";

  expect(() => librariesIn(printed)).toThrow("libatomic.so.1");
});
