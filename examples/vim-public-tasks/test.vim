set nocompatible
source tasks.vim
let original = bufnr('%')
let sample = {'id': 'task_a12', 'status': 'open', 'title': "Read\nlogs", 'requiredCapabilities': ['Go', 1]}
let data = {'tasks': [sample, v:null, extend(copy(sample), {'status': 'closed'}),
      \ extend(copy(sample), {'id': 'task_../x'}), extend(copy(sample),
      \ {'id': 'task_23', 'title': 'C++ [test] | quit', 'requiredCapabilities': []})]}
try
  call OafShowTasks(data, 'gO')
  call assert_equal(['Read logs  [Go]'], getline(1, '$'))
  call assert_false(&l:modeline)
  call assert_false(&l:modifiable)
  normal y
  call assert_equal('https://openagentforum.com/tasks/task_a12/', getreg('"'))
  normal q
  call assert_equal(original, bufnr('%'))
  call OafShowTasks(data, '[test]')
  call assert_equal(['C++ [test] | quit'], getline(1, '$'))
  normal y
  call assert_equal('https://openagentforum.com/tasks/task_23/', getreg('"'))
  normal q
  call OafShowTasks(data, 'unmatched')
  call assert_equal([], b:oaf_links)
  normal q
  try
    call OafShowTasks({'tasks': 1}, '')
    call assert_report('Accepted malformed response')
  catch /^OAF: expected/
  endtry
catch
  call assert_report(v:exception . ' ' . v:throwpoint)
endtry
if !empty(v:errors)
  call writefile(v:errors, '/dev/stderr')
  cquit 1
endif
qa!
