// Native HIST argument evaluation must not commit a mutating CALL argument.
#ifndef SDP_HIST_CALL_H
#define SDP_HIST_CALL_H
#include <algorithm>
#include <cctype>
#include <string>
#include "my_sys.h"
#include "sql/item_func.h"
#include "sql/parse_tree_nodes.h"
#include "sql/sql_call.h"
#include "sql/sdp_hist.h"

namespace sdp_hist_argument {
inline bool unsafe(Item *item) {
  if(item->type()==Item::SUBQUERY_ITEM||item->type()==Item::SUM_FUNC_ITEM) return true;
  if(item->type()!=Item::FUNC_ITEM) return false;
  const auto *function=static_cast<Item_func *>(item);
  const auto type=function->functype();
  if(type==Item_func::FUNC_SP||type==Item_func::UDF_FUNC||
     type==Item_func::SUSERVAR_FUNC||type==Item_func::DD_INTERNAL_FUNC) return true;
  if(type!=Item_func::UNKNOWN_FUNC) return false;
  std::string name=function->func_name();
  std::transform(name.begin(),name.end(),name.begin(),[](unsigned char c){return std::tolower(c);});
  // Native builtin AST purity registry. This never inspects SQL source text.
  const char *safe[]={"concat","concat_ws","repeat","lower","upper","coalesce","ifnull","nullif","if",
    "length","char_length","octet_length","substring","substr","left","right","trim","ltrim","rtrim",
    "replace","reverse","lpad","rpad","round","truncate","ceil","ceiling","floor","mod","pow","power",
    "sqrt","abs","sign","hex","unhex","md5","sha","sha1","sha2","ascii","char","date_format",
    "str_to_date","year","month","day","dayofmonth","hour","minute","second","timestampdiff","date_add",
    "date_sub","convert","cast_as_json","json_extract","json_unquote","json_object","json_array",
    "json_length","json_type","json_valid","json_merge_patch","json_merge_preserve","json_set","json_remove",
    "database","current_user","user","stardataparadise_actor","stardataparadise_capabilities",
    "stardataparadise_hist_session_id","stardataparadise_hist_branch","uuid","uuid_to_bin","bin_to_uuid"};
  return std::none_of(std::begin(safe),std::end(safe),[&](const char *candidate){return name==candidate;});
}
}
class PT_sdp_hist_call final : public Parse_tree_root {
  PT_call *m_call;
  PT_item_list *m_arguments;
  const char *m_operation;
 public:
  PT_sdp_hist_call(const POS &pos, PT_call *call, PT_item_list *arguments,
                   const char *operation)
      : Parse_tree_root(pos), m_call(call), m_arguments(arguments),
        m_operation(operation) {}
  Sql_cmd *make_cmd(THD *thd) override {
    Sql_cmd *command=m_call->make_cmd(thd);
    if(!command) return nullptr;
    for(Item *argument:m_arguments->value) {
      auto reject=[](Item *item){return sdp_hist_argument::unsafe(item);};
      if(argument->walk(&Item::walk_helper_thunk<decltype(reject)>,
          enum_walk::PREFIX|enum_walk::SUBQUERY,reinterpret_cast<uchar *>(&reject))) {
        my_printf_error(62084,"620084: HIST arguments require supported readonly scalar expressions",MYF(0));
        return nullptr;
      }
    }
    static_cast<Sql_cmd_call *>(command)->sdp_enable_hist(m_operation);
    return command;
  }
};
#endif
