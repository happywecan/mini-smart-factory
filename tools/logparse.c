/*
 * logparse — 機台事件 log 解析器。
 *
 * 輸入格式（一行一筆，以 '\n' 或 '\r\n' 結尾）：
 *     2026-01-05T00:03:53.751Z|LITHO-01|TRACK_IN|L00001|2*A7
 *     ^ts(24字元)             ^機台     ^事件      ^lot   ^站序 ^XOR校驗碼
 * 校驗碼 = '*' 之前所有位元組做 XOR，以 2 位大寫 16 進位表示。
 *
 * 輸出：stdout 為 CSV（ts,tool_id,event,lot_id,step_seq），只含通過驗證的行（重送的重複行照樣輸出，
 *       去重交給下游）。stderr 一行統計：
 *           total=N ok=N bad_checksum=N malformed=N too_long=N
 *
 * 判定順序（同一行只歸類一次，所以統計相加等於 total）：
 *     1. 長度超過 MAX_LINE            → too_long
 *     2. 沒有「*」加 2 位大寫 16 進位結尾   → malformed
 *     3. 校驗碼不符                     → bad_checksum
 *     4. 欄位格式不合                    → malformed
 * 先驗校驗碼再驗欄位：單一位元組損毀必定改變 XOR，所以一定歸入 bad_checksum，不會被誤判成格式錯誤。
 *
 * 為什麼用 C：資料量大時（一天上百萬行）逐位元組處理、不配置記憶體、一趟掃完；
 * 並且是練習「不信任輸入」的寫法——每個指標存取前都先確認邊界。
 *
 * 編譯：gcc -O2 -Wall -Wextra -o tools/logparse tools/logparse.c
 * 用法：logparse FILE   或   logparse -   （從 stdin 讀）
 * 結束碼：0 正常（即使有壞行）；2 無法開啟檔案；1 用法錯誤
 */
#include <stdio.h>
#include <string.h>

#define MAX_LINE 255

typedef struct {
    unsigned long total, ok, bad_checksum, malformed, too_long;
} Stats;

static int is_digit(char c) { return c >= '0' && c <= '9'; }
static int is_upper(char c) { return c >= 'A' && c <= 'Z'; }
static int is_hex_upper(char c) { return is_digit(c) || (c >= 'A' && c <= 'F'); }

static int hex_val(char c) { return is_digit(c) ? c - '0' : c - 'A' + 10; }

static int two_digits(const char *s) { return (s[0] - '0') * 10 + (s[1] - '0'); }

/* "YYYY-MM-DDTHH:MM:SS.mmmZ"，固定 24 字元 */
static int valid_ts(const char *s, size_t n) {
    static const char shape[] = "dddd-dd-ddTdd:dd:dd.dddZ";
    size_t i;
    if (n != 24) return 0;
    for (i = 0; i < 24; i++) {
        if (shape[i] == 'd') {
            if (!is_digit(s[i])) return 0;
        } else if (s[i] != shape[i]) {
            return 0;
        }
    }
    {
        int mo = two_digits(s + 5), d = two_digits(s + 8), h = two_digits(s + 11);
        int mi = two_digits(s + 14), se = two_digits(s + 17);
        if (mo < 1 || mo > 12 || d < 1 || d > 31 || h > 23 || mi > 59 || se > 59) return 0;
    }
    return 1;
}

/* 機台：1~8 個大寫字母 + '-' + 2 位數字，例如 LITHO-01 */
static int valid_tool(const char *s, size_t n) {
    size_t letters = 0;
    while (letters < n && is_upper(s[letters])) letters++;
    return letters >= 1 && letters <= 8 && n == letters + 3 && s[letters] == '-' &&
           is_digit(s[letters + 1]) && is_digit(s[letters + 2]);
}

static int valid_event(const char *s, size_t n) {
    return (n == 8 && memcmp(s, "TRACK_IN", 8) == 0) || (n == 9 && memcmp(s, "TRACK_OUT", 9) == 0);
}

/* lot：1 個大寫字母 + 5 位數字，例如 L00001 */
static int valid_lot(const char *s, size_t n) {
    size_t i;
    if (n != 6 || !is_upper(s[0])) return 0;
    for (i = 1; i < 6; i++)
        if (!is_digit(s[i])) return 0;
    return 1;
}

static int valid_step(const char *s, size_t n) { return n == 1 && s[0] >= '1' && s[0] <= '9'; }

/* 處理一行（不含換行）。line 內容會被修改（'|' 換成 '\0'）。 */
static void handle_line(char *line, size_t len, int saw_nul, Stats *st) {
    char *f[5];
    size_t fl[5];
    size_t payload_len, i;
    int nf = 0;
    unsigned char x = 0;

    st->total++;
    if (saw_nul) { st->malformed++; return; }

    /* 校驗碼欄位：結尾必須剛好是 '*' + 2 位大寫 16 進位 */
    if (len < 4 || line[len - 3] != '*' || !is_hex_upper(line[len - 2]) || !is_hex_upper(line[len - 1])) {
        st->malformed++;
        return;
    }
    payload_len = len - 3;
    for (i = 0; i < payload_len; i++) x ^= (unsigned char)line[i];
    if (x != (unsigned char)(hex_val(line[len - 2]) * 16 + hex_val(line[len - 1]))) {
        st->bad_checksum++;
        return;
    }

    /* 欄位：恰好 5 個，以 '|' 分隔。payload 裡出現 '*' 視為格式錯誤 */
    line[payload_len] = '\0'; /* 截掉 "*XX"，否則最後一個欄位會連校驗碼一起輸出 */
    f[0] = line;
    for (i = 0; i < payload_len; i++) {
        if (line[i] == '*') { st->malformed++; return; }
        if (line[i] == '|') {
            if (nf >= 4) { st->malformed++; return; }
            fl[nf] = (size_t)(&line[i] - f[nf]);
            line[i] = '\0';
            f[++nf] = &line[i + 1];
        }
    }
    if (nf != 4) { st->malformed++; return; }
    fl[4] = (size_t)(&line[payload_len] - f[4]);

    if (!valid_ts(f[0], fl[0]) || !valid_tool(f[1], fl[1]) || !valid_event(f[2], fl[2]) ||
        !valid_lot(f[3], fl[3]) || !valid_step(f[4], fl[4])) {
        st->malformed++;
        return;
    }
    st->ok++;
    /* 欄位都已驗證為安全字元（無逗號、引號、換行），可直接輸出 CSV，不需跳脫 */
    printf("%s,%s,%s,%s,%s\n", f[0], f[1], f[2], f[3], f[4]);
}

static int run(FILE *in) {
    char buf[MAX_LINE + 1];
    size_t len = 0;
    int c, overflow = 0, saw_nul = 0, have_data = 0;
    Stats st = {0, 0, 0, 0, 0};

    puts("ts,tool_id,event,lot_id,step_seq");
    while ((c = fgetc(in)) != EOF) {
        if (c == '\n') {
            if (len > 0 && buf[len - 1] == '\r') len--;
            if (overflow) {
                st.total++;
                st.too_long++;
            } else if (len > 0 || saw_nul) {
                handle_line(buf, len, saw_nul, &st);
            }
            len = 0; overflow = 0; saw_nul = 0; have_data = 0;
            continue;
        }
        have_data = 1;
        if (c == '\0') saw_nul = 1;
        if (len < MAX_LINE) buf[len++] = (char)c;
        else overflow = 1;  /* 超長：繼續讀到行尾丟掉，不存 */
    }
    if (have_data) { /* 最後一行沒有換行 */
        if (len > 0 && buf[len - 1] == '\r') len--;
        if (overflow) { st.total++; st.too_long++; }
        else if (len > 0 || saw_nul) handle_line(buf, len, saw_nul, &st);
    }
    fprintf(stderr, "total=%lu ok=%lu bad_checksum=%lu malformed=%lu too_long=%lu\n",
            st.total, st.ok, st.bad_checksum, st.malformed, st.too_long);
    return 0;
}

int main(int argc, char **argv) {
    FILE *in;
    int rc;
    if (argc != 2) {
        fprintf(stderr, "usage: %s FILE|-\n", argv[0]);
        return 1;
    }
    if (strcmp(argv[1], "-") == 0) {
        in = stdin;
    } else {
        in = fopen(argv[1], "rb");
        if (!in) {
            perror(argv[1]);
            return 2;
        }
    }
    rc = run(in);
    if (in != stdin) fclose(in);
    return rc;
}
