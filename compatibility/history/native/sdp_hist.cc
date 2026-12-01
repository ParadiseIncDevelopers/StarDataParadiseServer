// StarDataParadise HIST native transaction capture. GPL-2.0-only.
#include "sql/sdp_hist.h"
#include <algorithm>
#include <cstdlib>
#include <memory>
#include <mutex>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>
#include "my_base.h"
#include "my_sys.h"
#include "mysqld_error.h"
#include "sql/auth/sql_security_ctx.h"
#include "sql/dd/cache/dictionary_client.h"
#include "sql/dd/types/table.h"
#include "sql/dd/types/foreign_key.h"
#include "sql/field.h"
#include "sql/handler.h"
#include "sql/binlog.h"
#include "sql/query_options.h"
#include "sql/mysqld.h"
#include "sql/sql_base.h"
#include "sql/sql_class.h"
#include "sql/sql_lex.h"
#include "sql/sdp_routine_guard.h"
#include "sql/statement/ed_connection.h"
#include "sql/system_variables.h"
#include "sql/table.h"
#include "sql/transaction.h"
#include "sql/transaction_info.h"
#include "sql/xa.h"
#include "sql_string.h"

namespace {
struct Context {
  std::vector<std::string> changes;
  std::vector<std::pair<std::string, size_t>> savepoints;
  size_t statement_start{0}, bytes{0};
  bool internal{false};
};
// Execute the no-result journal fragment as an independent routine frame.
// Statement_runnable otherwise attaches its parsed CALL to the surrounding
// procedure and incorrectly requires CLIENT_MULTI_RESULTS from Protocol_local.
class Routine_context_guard {
  THD *m_thd;
  sp_rcontext *m_saved;
 public:
  explicit Routine_context_guard(THD *thd)
      : m_thd(thd), m_saved(thd->sp_runtime_ctx) { thd->sp_runtime_ctx = nullptr; }
  ~Routine_context_guard() { m_thd->sp_runtime_ctx = m_saved; }
};
std::mutex contexts_mutex;
std::unordered_map<THD *, std::unique_ptr<Context>> contexts;
Context *context(THD *thd, bool create = false) {
  std::lock_guard<std::mutex> guard(contexts_mutex);
  auto it = contexts.find(thd);
  if (it != contexts.end()) return it->second.get();
  if (!create) return nullptr;
  return (contexts[thd] = std::make_unique<Context>()).get();
}
bool failure(THD *thd, const char *message) {
  const unsigned long public_code = std::strtoul(message, nullptr, 10);
  const unsigned int classic_code = public_code >= 620000 && public_code < 621000
      ? static_cast<unsigned int>(62000 + public_code - 620000) : 62001;
  my_printf_error(classic_code, "%s", MYF(0), message);
  return true;
}
bool application_schema(const char *name) {
  std::string db(name ? name : "");
  return db != "mysql" && db != "sys" && db != "information_schema" &&
         db != "performance_schema" && db.compare(0, 4, "sdp_") != 0;
}
std::string principal(const Security_context &security) {
  std::string out;
  const auto component = [&out](LEX_CSTRING value) {
    for (size_t i = 0; i < value.length; ++i) {
      if (value.str[i] == '@' || value.str[i] == '\\') out += '\\';
      out += value.str[i];
    }
  };
  component(security.priv_user()); out += '@'; component(security.priv_host());
  return out;
}
bool selected_schema(const char *schema) {
  const char *list = opt_sdp_hist_schemas;
  if (!schema || !list || !application_schema(schema)) return false;
  std::string_view remaining(list), name(schema);
  while (!remaining.empty()) {
    const auto separator = remaining.find(',');
    if (remaining.substr(0, separator) == name) return true;
    if (separator == std::string_view::npos) break;
    remaining.remove_prefix(separator + 1);
  }
  return false;
}
bool tracked(THD *thd, TABLE *table) {
  if (!opt_sdp_hist_sql || !table ||
      table->s->tmp_table != NO_TMP_TABLE || thd->is_attachable_ro_transaction_active() ||
      thd->is_attachable_rw_transaction_active()) return false;
  Context *ctx = context(thd);
  if (ctx && ctx->internal) return false;
  return selected_schema(table->s->db.str);
}
std::string quote(const char *text, size_t length) {
  std::string out{"\""};
  static const char digits[] = "0123456789abcdef";
  for (size_t i = 0; i < length; ++i) {
    unsigned char c = static_cast<unsigned char>(text[i]);
    if (c == '"' || c == '\\') { out += '\\'; out += c; }
    else if (c < 32) { out += "\\u00"; out += digits[c >> 4]; out += digits[c & 15]; }
    else out += c;
  }
  return out + '"';
}
std::string quote(const std::string &value) { return quote(value.data(), value.size()); }
std::string hex(const char *data, size_t length) {
  static const char digits[] = "0123456789abcdef";
  std::string out; out.reserve(length * 2);
  for (size_t i = 0; i < length; ++i) {
    unsigned char c = static_cast<unsigned char>(data[i]);
    out += digits[c >> 4]; out += digits[c & 15];
  }
  return out;
}
std::string image(TABLE *table, const unsigned char *record) {
  if (!record) return "null";
  const ptrdiff_t offset = record - table->record[0];
  std::string out{"{"};
  for (uint i = 0; i < table->s->fields; ++i) {
    Field *field = table->field[i];
    if (i) out += ',';
    out += quote(field->field_name, strlen(field->field_name)); out += ':';
    field->move_field_offset(offset);
    if (field->is_null()) out += "null";
    else {
      String buffer, converted;
      String *value = field->val_str(&buffer);
      uint errors = 0;
      if (!value) out += "null";
      else {
        const bool copy_error=converted.copy(value->ptr(), value->length(), field->charset(),
                                             &my_charset_utf8mb4_bin, &errors);
        int utf8_error=0;
        const char *utf8=converted.length()?converted.ptr():"";
        const size_t utf8_length=my_charset_utf8mb4_bin.cset->well_formed_len(
            &my_charset_utf8mb4_bin,utf8,utf8+converted.length(),
            converted.length(),&utf8_error);
        // Binary -> UTF-8 copy may preserve arbitrary bytes rather than
        // transcode them. The raw hex is authoritative; display invalid text
        // as ASCII hex so the enclosing journal JSON always stays valid UTF-8.
        const std::string display=copy_error||errors||utf8_error||utf8_length!=converted.length()
            ? "0x"+hex(value->ptr(),value->length())
            : std::string(utf8,converted.length());
        out += "{\"type\":" + std::to_string(field->type()) + ",\"charset\":" +
               quote(field->charset()->csname, strlen(field->charset()->csname)) +
               ",\"hex\":" + quote(hex(value->ptr(), value->length())) +
               ",\"value\":" + quote(display) + '}';
      }
    }
    field->move_field_offset(-offset);
  }
  return out + '}';
}
}

bool sdp_hist_validate(THD *thd, TABLE *table) {
  if (!tracked(thd, table)) {
    if (!opt_sdp_hist_sql || !opt_sdp_hist_schemas || !*opt_sdp_hist_schemas || !table ||
        !table->s->foreign_key_parents || table->s->tmp_table != NO_TMP_TABLE)
      return false;
    // InnoDB cascades do not reenter this handler. A write in an unselected
    // parent schema must not mutate tracked children without a revision.
    const dd::cache::Dictionary_client::Auto_releaser release(thd->dd_client());
    const dd::Table *definition = nullptr;
    if (thd->dd_client()->acquire(table->s->db.str, table->s->table_name.str,
                                  &definition) || !definition)
      return thd->is_error() || failure(thd, "620004: HIST cannot check foreign key parent identity");
    for (const auto *foreign_key : definition->foreign_key_parents())
      if (selected_schema(foreign_key->child_schema_name().c_str()))
        return failure(thd, "620011: HIST foreign-key capture requires engine cascade acceptance");
    return false;
  }
  if (thd->slave_thread ||
      (mysql_bin_log.is_open() && (thd->variables.option_bits & OPTION_BIN_LOG) &&
       (!opt_sdp_hist_local_binlog || !thd->is_current_stmt_binlog_format_row())))
    return failure(thd, "620014: HIST binlog/replication transaction capture requires separate acceptance");
  if (strcmp(table->file->table_type(), "InnoDB") || table->s->primary_key == MAX_KEY)
    return failure(thd, "620001: HIST requires InnoDB and an explicit primary key");
  if (thd->get_transaction()->xid_state()->check_has_uncommitted_xa())
    return failure(thd, "620002: HIST XA capture is not enabled");
  if (table->s->foreign_keys || table->s->foreign_key_parents)
    return failure(thd, "620011: HIST foreign-key capture requires engine cascade acceptance");
  for (uint i = 0; i < table->s->fields; ++i) {
    if (table->field[i]->type() == MYSQL_TYPE_TIMESTAMP ||
        table->field[i]->type() == MYSQL_TYPE_TIMESTAMP2)
      return failure(thd, "620049: HIST TIMESTAMP capture requires a canonical UTC image codec");
    if (table->field[i]->is_gcol())
      return failure(thd, "620003: HIST generated-column capture is not enabled");
  }
  return false;
}

void sdp_hist_prepare_read(THD *thd, TABLE *table) {
  if (!tracked(thd, table)) return;
  bitmap_set_all(table->read_set);
  table->no_keyread = true;
  table->file->column_bitmaps_signal();
}

bool sdp_hist_reject_bulk(THD *thd, TABLE *table, bool truncate) {
  if (!tracked(thd, table)) return false;
  if (truncate) failure(thd, "620012: HIST TRUNCATE has no row write set; use DELETE");
  return true;
}

bool sdp_hist_check_statement(THD *thd) {
  if (!opt_sdp_hist_sql) return false;
  Context *ctx = context(thd); if (ctx && ctx->internal) return false;
  switch (thd->lex->sql_command) {
    case SQLCOM_ALTER_TABLE: case SQLCOM_DROP_TABLE: case SQLCOM_RENAME_TABLE:
    case SQLCOM_TRUNCATE: case SQLCOM_DROP_DB: case SQLCOM_ALTER_DB:
      if ((thd->lex->sql_command == SQLCOM_DROP_DB || thd->lex->sql_command == SQLCOM_ALTER_DB) &&
          selected_schema(thd->lex->name.str))
        return failure(thd, "620013: HIST schema-changing commands await catalog revision support");
      for (Table_ref *table = thd->lex->query_tables; table; table = table->next_global)
        if (selected_schema(table->db ? table->db : thd->db().str))
          return failure(thd, "620013: HIST schema-changing commands await catalog revision support");
      return false;
    default: return false;
  }
}

bool sdp_hist_capture(THD *thd, TABLE *table, const unsigned char *before,
                      const unsigned char *after) {
  if (!tracked(thd, table)) return false;
  Context *ctx = context(thd, true);
  const dd::cache::Dictionary_client::Auto_releaser releaser(thd->dd_client());
  const dd::Table *definition = nullptr;
  if (thd->dd_client()->acquire(table->s->db.str, table->s->table_name.str, &definition) || !definition)
    return failure(thd, "620004: HIST cannot acquire stable dictionary object identity");
  std::string key_columns{"["}, schema{"["};
  const KEY &key = table->key_info[table->s->primary_key];
  for (uint i = 0; i < key.user_defined_key_parts; ++i) {
    if (i) key_columns += ',';
    key_columns += quote(key.key_part[i].field->field_name, strlen(key.key_part[i].field->field_name));
  }
  key_columns += ']';
  for (uint i = 0; i < table->s->fields; ++i) {
    Field *field = table->field[i];
    // CHAR/VARCHAR sql_type writes directly into the supplied buffer, while
    // ENUM/SET may grow it through String::append. Supply the same writable
    // buffer contract as native SHOW rather than a null default String.
    char type_buffer[512]{};
    String type(type_buffer,sizeof(type_buffer),system_charset_info);
    type.length(0);
    field->sql_type(type);
    if (i) schema += ',';
    schema += "[" + quote(field->field_name, strlen(field->field_name)) + ',' +
              quote(type.ptr(), type.length()) + ',' + std::to_string(field->all_flags()) + ',' +
              std::to_string(field->charset()->number) + ']';
  }
  schema += ']';
  std::string change = "{\"schema\":" + quote(table->s->db.str, table->s->db.length) +
      ",\"table\":" + quote(table->s->table_name.str, table->s->table_name.length) +
      ",\"object_id\":" + quote(std::to_string(definition->id())) +
      ",\"engine_id\":" + quote(std::to_string(definition->se_private_id())) +
      ",\"effective_actor\":" + quote(principal(*thd->security_context())) +
      ",\"definition\":" + schema + ",\"key_columns\":" + key_columns +
      ",\"operation\":" + quote(!before ? "insert" : !after ? "delete" : "update") +
      ",\"before\":" + image(table, before) + ",\"after\":" + image(table, after) + '}';
  if (ctx->bytes + change.size() > 8 * 1024 * 1024)
    return failure(thd, "620005: HIST transaction write set exceeds the 8 MiB capture limit");
  ctx->bytes += change.size(); ctx->changes.push_back(std::move(change));
  return false;
}

bool sdp_hist_publish(THD *thd, bool merge_statement) {
  if (!opt_sdp_hist_sql) return false;
  Context *ctx = context(thd);
  if (!ctx || ctx->internal || ctx->changes.empty()) return false;
  sdp_native::Routine_guard publisher_pin, key_pin;
  if (publisher_pin.pin(thd, "sdp_hist", "publish", "__sdp_hist_internal",
                        "localhost", dd::View::ST_INVOKER) ||
      key_pin.pin(thd, "sdp_hist", "key_hash", "__sdp_hist_internal",
                  "localhost", dd::View::ST_INVOKER, true)) {
    if (!thd->is_error())
      return failure(thd, "620087: HIST private journal routine metadata changed");
    return true;
  }
  std::string payload{"["};
  for (const auto &change : ctx->changes) { if (payload.size() > 1) payload += ','; payload += change; }
  payload += ']';
  const std::string actor = principal(thd->m_main_security_ctx);
  std::string query = "CALL sdp_hist.publish(CONVERT(0x" + hex(actor.data(), actor.size()) +
      " USING utf8mb4),CONVERT(0x" + hex(payload.data(), payload.size()) + " USING utf8mb4))";
  bool error = false; unsigned int error_number = 0;
  std::string error_message;
  ctx->internal = true;
  {
    Open_tables_backup tables_backup;
    Query_tables_list query_tables_backup;
    Sub_statement_state substatement_backup;
    thd->lex->reset_n_backup_query_tables_list(&query_tables_backup);
    thd->reset_n_backup_open_tables_state(&tables_backup, 0);
    thd->reset_sub_statement_state(&substatement_backup, SUB_STMT_FUNCTION);
    Security_context internal_security(thd);
    Security_context *caller_security = nullptr;
    const LEX_CSTRING publisher{STRING_WITH_LEN("__sdp_hist_internal")};
    const LEX_CSTRING local_host{STRING_WITH_LEN("localhost")};
    error = internal_security.change_security_context(
        thd, publisher, local_host, "sdp_hist", &caller_security, true);
    if (error) {
      error_number = thd->get_stmt_da()->mysql_errno();
      error_message = thd->get_stmt_da()->message_text();
      thd->clear_error();
    } else if (internal_security.master_access("sdp_hist") != 0) {
      error = true; error_number = 62048;
      error_message = "620048: HIST private publisher must not have global grants";
    } else {
      Routine_context_guard standalone_routine(thd);
      Ed_connection connection(thd);
      LEX_STRING source{query.data(), query.size()};
      error = connection.execute_direct(source);
      if (error) {
        error_number = connection.get_last_errno();
        error_message = connection.get_last_error();
      }
    }
    internal_security.restore_security_context(thd, caller_security);
    close_thread_tables(thd);
    thd->restore_sub_statement_state(&substatement_backup);
    // The journal participates in the user transaction. Keep its transactional
    // metadata locks until that transaction ends, including against admin DDL.
    tables_backup.mdl_system_tables_svp = thd->mdl_context.mdl_savepoint();
    thd->restore_backup_open_tables_state(&tables_backup);
    thd->lex->restore_backup_query_tables_list(&query_tables_backup);
  }
  // An explicit COMMIT has no STMT transaction of its own. Merge the journal's
  // statement work into SESSION before the enclosing real transaction commit.
  if (!error && merge_statement) error = trans_commit_stmt(thd);
  ctx->internal = false;
  if (error) {
    std::string message = "620006: HIST journal could not join the data transaction";
    if (error_number) message += " (" + std::to_string(error_number) + ": " + error_message + ")";
    failure(thd, message.c_str());
  }
  return error;
}

void sdp_hist_statement(THD *thd, bool committed) {
  if (!opt_sdp_hist_sql) return;
  Context *ctx = context(thd);
  if (!ctx || ctx->internal) return;
  if (committed) ctx->statement_start = ctx->changes.size();
  else { ctx->changes.resize(ctx->statement_start); ctx->bytes = 0; for (const auto &c : ctx->changes) ctx->bytes += c.size(); }
}
void sdp_hist_clear(THD *thd) {
  if (!opt_sdp_hist_sql) return;
  std::lock_guard<std::mutex> guard(contexts_mutex);
  auto found = contexts.find(thd);
  if (found != contexts.end() && !found->second->internal) contexts.erase(found);
}
void sdp_hist_savepoint(THD *thd, const char *name, size_t length, int action) {
  if (!opt_sdp_hist_sql) return;
  Context *ctx = context(thd, true); if (ctx->internal) return;
  std::string key(name, length);
  auto found = std::find_if(ctx->savepoints.begin(), ctx->savepoints.end(),
      [&key](const auto &p) {
        return my_strnncoll(system_charset_info,
            reinterpret_cast<const uchar *>(p.first.data()), p.first.size(),
            reinterpret_cast<const uchar *>(key.data()), key.size()) == 0;
      });
  if (action == 0) {
    if (found != ctx->savepoints.end()) ctx->savepoints.erase(found);
    ctx->savepoints.emplace_back(key, ctx->changes.size());
  } else if (found != ctx->savepoints.end()) {
    if (action == 1) {
      ctx->changes.resize(found->second); ctx->statement_start = ctx->changes.size();
      ctx->bytes = 0; for (const auto &change : ctx->changes) ctx->bytes += change.size();
      ctx->savepoints.erase(found + 1, ctx->savepoints.end());
    } else ctx->savepoints.erase(found);
  }
}
