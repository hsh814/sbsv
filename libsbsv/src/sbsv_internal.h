#ifndef SBSV_INTERNAL_H
#define SBSV_INTERNAL_H

#include "../include/sbsv.h"

/* Reuse the packed pointer table and token bytes across lines. On a syntax
 * error the completed tokens and any unfinished token remain available for
 * deciding whether the line belongs to an ignored schema. Free items once. */
typedef struct {
    char** items;
    size_t capacity;
    size_t count;
    char* partial;
} sbsv_token_buffer;

sbsv_status sbsv_scan_tokens(
    const char* line, size_t length, int strict, sbsv_token_buffer* buffer
);

/* Index in registration order, stable across reallocations of parser schemas. */
size_t sbsv_row_schema_index(const sbsv_row* row);

#endif
