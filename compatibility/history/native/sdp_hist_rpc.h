// Native HIST SQL is bound to the installed product routines for each execution.
#ifndef SQL_SDP_HIST_RPC_H
#define SQL_SDP_HIST_RPC_H
#include <memory>
#include <string_view>
#include <vector>
#include "my_sys.h"
#include "sql/sdp_routine_guard.h"

class Sdp_hist_rpc_guard final {
  std::vector<std::unique_ptr<sdp_native::Routine_guard>> m_pins;

  bool routine(THD *thd, const char *name, bool function = false) {
    auto guard = std::make_unique<sdp_native::Routine_guard>();
    if (guard->pin(thd, "sdp_hist", name, "__sdp_hist_internal", "localhost",
                   dd::View::ST_INVOKER, function)) {
      if (!thd->is_error())
        my_printf_error(62087, "620087: HIST native command routine metadata changed", MYF(0));
      return true;
    }
    m_pins.push_back(std::move(guard));
    return false;
  }

 public:
  bool pin(THD *thd, const char *operation) {
    if (!operation) return false;
    if (routine(thd, "command")) return true;
    const std::string_view kind(operation);
    if (kind != "apply" && kind != "revert_preview" && kind != "restore_preview") return false;
    if (routine(thd, kind == "apply" ? "apply_plan" : "preview") ||
        routine(thd, "check_source")) return true;
    for (const char *name : {"ident_sql", "value_sql", "image_predicate",
                             "source_fingerprint", "step_sql", "key_hash"})
      if (routine(thd, name, true)) return true;
    return false;
  }
};
#endif
