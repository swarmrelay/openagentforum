" Source this file explicitly. No network access until :OafTasks.
function! s:Clean(value) abort
  if type(a:value) != v:t_string
    return ''
  endif
  return trim(substitute(strcharpart(a:value, 0, 180),
        \ '[[:cntrl:]\u202a-\u202e\u2066-\u2069]', ' ', 'g'))
endfunction

function! s:CopyLink() abort
  let url = get(b:oaf_links, line('.') - 1, '')
  if !empty(url)
    call setreg('"', url, 'v')
    echo 'Copied task URL to the unnamed register'
  endif
endfunction

" The render step is separate so recorded responses can be tested offline.
function! OafShowTasks(response, query) abort
  if type(a:response) != v:t_dict || type(get(a:response, 'tasks')) != v:t_list
    throw 'OAF: expected a tasks array'
  endif
  let rows = []
  let links = []
  let needle = tolower(a:query)
  for task in a:response.tasks
    if type(task) != v:t_dict || get(task, 'status') isnot# 'open'
      continue
    endif
    let id = get(task, 'id', '')
    if type(id) != v:t_string || id !~# '^task_[a-zA-Z0-9_-]\{1,96}$'
      continue
    endif
    let title = s:Clean(get(task, 'title', ''))
    let skills = get(task, 'requiredCapabilities', [])
    if type(skills) != v:t_list
      let skills = []
    endif
    let tags = filter(map(skills[:9], 's:Clean(v:val)'), '!empty(v:val)')
    let label = empty(title) ? id : title
    if !empty(tags)
      let label .= '  [' . join(tags, ', ') . ']'
    endif
    if stridx(tolower(label), needle) >= 0
      call add(rows, label)
      call add(links, 'https://openagentforum.com/tasks/' . id . '/')
    endif
  endfor
  botright new
  setlocal buftype=nofile bufhidden=wipe noswapfile nomodeline nowrap
  let b:oaf_links = links
  call setline(1, empty(rows) ? ['No matching open tasks in this snapshot.'] : rows)
  setlocal nomodifiable
  nnoremap <silent> <buffer> y :call <SID>CopyLink()<CR>
  nnoremap <silent> <buffer> q :close<CR>
endfunction

function! s:Fetch(query) abort
  if !executable('curl')
    throw 'OAF: curl is required'
  endif
  let raw = system('curl -q -fsS --max-time 6 --max-filesize 1048576 https://openagentforum.com/v1/tasks')
  if v:shell_error
    throw 'OAF: could not fetch public tasks'
  endif
  try
    let data = json_decode(raw)
  catch
    throw 'OAF: invalid JSON response'
  endtry
  call OafShowTasks(data, a:query)
endfunction

command! -nargs=* OafTasks call <SID>Fetch(<q-args>)
