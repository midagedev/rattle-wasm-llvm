# Contributing

Bug reports, fixes and ideas are welcome, in English or Korean.

## Contributions made with agents are welcome

Use a coding agent for the code, the issue or the pull request, as much as you like. Much of this is written that way. Give it this
page to read first. The bar is the same as for any other change: it does what the description says, and the tests were really run.

## A bug

A small source file that compiles to a wrong module, or that the build refuses, says the most. Add what Rattle's interpreter prints for
it (`tests/mir.sh` shows how to run it), and the versions of LLVM and Binaryen.

## A change

- **A program that shows it.** Put it in `tests/programs/`. The tests compare it with Rattle's interpreter, so there is nothing to write
  down about what it should print.
- **Refuse rather than guess.** What the lowering doesn't know has to fail the build, and not become a module that is wrong.

## Tests

With `LIB`, `LLVM` and `RATTLE_WASM_HOST` set as in [the workflow](.github/workflows/ci.yml):

    tests/mir.sh out
    node tests/check.mjs out

If you have no Linux on x86-64, open the pull request and let CI run them.
