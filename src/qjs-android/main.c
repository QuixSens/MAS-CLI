/* The JavaScript engine yt-dlp needs on the phone for a signed-in (age-restricted) video: QuickJS-ng with only what
 * yt-dlp asks of its `qjs`: "--help" names the version, "--script FILE" runs a file. Built as libqjs.so (an
 * executable the app starts, like the bridge) by scripts\Build-QuickJS-Android.ps1. */
#include <stdio.h>
#include <string.h>
#include "quickjs.h"
#include "quickjs-libc.h"

int main(int argc, char **argv) {
    if (argc != 3 || strcmp(argv[1], "--script") != 0) {
        printf("QuickJS-ng version %s\n", JS_GetVersion());
        return 1;
    }
    JSRuntime *rt = JS_NewRuntime();
    js_std_init_handlers(rt);
    JS_SetMaxStackSize(rt, 4 * 1024 * 1024);
    JSContext *ctx = JS_NewContext(rt);
    js_std_add_helpers(ctx, 0, NULL);
    size_t len;
    uint8_t *code = js_load_file(ctx, &len, argv[2]);
    if (!code) {
        fprintf(stderr, "cannot read %s\n", argv[2]);
        return 2;
    }
    int failed = 0;
    JSValue result = JS_Eval(ctx, (const char *)code, len, argv[2], JS_EVAL_TYPE_GLOBAL);
    if (JS_IsException(result)) {
        js_std_dump_error(ctx);
        failed = 1;
    }
    JS_FreeValue(ctx, result);
    js_free(ctx, code);
    if (!failed)
        failed = js_std_loop(ctx) != 0;
    js_std_free_handlers(rt);
    JS_FreeContext(ctx);
    JS_FreeRuntime(rt);
    return failed;
}
