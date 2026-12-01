// StarDataParadise HIST native transaction capture. GPL-2.0-only.
#ifndef SQL_SDP_HIST_H
#define SQL_SDP_HIST_H
#include <cstddef>
extern bool opt_sdp_hist_sql;
extern bool opt_sdp_hist_local_binlog;
extern char *opt_sdp_hist_schemas;

class THD;
struct TABLE;
bool sdp_hist_validate(THD *, TABLE *);
void sdp_hist_prepare_read(THD *, TABLE *);
bool sdp_hist_reject_bulk(THD *, TABLE *, bool truncate);
bool sdp_hist_check_statement(THD *);
bool sdp_hist_capture(THD *, TABLE *, const unsigned char *, const unsigned char *);
bool sdp_hist_publish(THD *, bool merge_statement);
void sdp_hist_statement(THD *, bool committed);
void sdp_hist_clear(THD *);
void sdp_hist_savepoint(THD *, const char *, size_t, int action);
#endif
