# Run with jq -es. In stopped mode, the journal tail is the end, and
# $observed_head is the last API head observed before stopping the controller.
def sequence: type == "number" and . >= 0 and . <= 9007199254740991 and . == floor;
def quiet_range($last_seq):
  map(select(.seq > $start and .seq <= $last_seq)) |
  length == ($last_seq - $start) and
  all(to_entries[];
    .value.seq == ($start + .key + 1) and
    (.value.type == "controller.started" or .value.type == "storage.binding.not_configured"));

if ($start | sequence) and ($observed_head | sequence) and $observed_head >= $start
   and all(.[]; type == "object" and (.seq | sequence and . >= $start) and (.type | type == "string"))
then
  if $mode == "running" and all(.[]; .seq <= $observed_head) and quiet_range($observed_head) then $observed_head
  elif $mode == "stopped" and length > 0 then
    .[-1].seq as $last_seq |
    if .[0].seq == $start and ([.[] | select(.seq == $start)] | length) == 1
       and $last_seq >= $observed_head and all(.[]; .seq <= $last_seq) and quiet_range($last_seq)
    then $last_seq else false end
  else false end
else false end
