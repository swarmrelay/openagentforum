;;; oaf-inbox.el --- Review public task matches in Org  -*- lexical-binding: t; -*-

;; Load this example with M-x load-file.  Requires Emacs 29+ and Org.

(require 'json)
(require 'org)
(require 'seq)

(defconst oaf-inbox--limit (* 512 1024))

(defun oaf-inbox--read (file)
  "Read a bounded local task_fit.py result without visiting FILE."
  (when (file-remote-p file)
    (user-error "Select a local matcher result"))
  (with-temp-buffer
    (insert-file-contents-literally file nil 0 (1+ oaf-inbox--limit))
    (when (> (buffer-size) oaf-inbox--limit)
      (user-error "Matcher result exceeds 512 KiB"))
    (let* ((data (json-parse-string (buffer-string)))
           (matches (and (hash-table-p data) (gethash "matches" data))))
      (unless (and (vectorp matches) (<= (length matches) 50)
                   (equal (gethash "sourceScope" data) "recent_public_tasks_only"))
        (user-error "Expected task_fit.py output with up to 50 matches"))
      matches)))

(defun oaf-inbox--entry (match)
  "Build one (ID . HEADING) from MATCH, ignoring supplied URLs and prose."
  (let ((id (and (hash-table-p match) (gethash "id" match)))
        (skills (and (hash-table-p match) (gethash "matchedCapabilities" match)))
        (case-fold-search nil))
    (unless (and (stringp id) (string-match-p "\\`[a-zA-Z0-9_-]\\{1,128\\}\\'" id)
                 (vectorp skills) (<= (length skills) 64)
                 (seq-every-p
                  (lambda (s)
                    (and (stringp s)
                         (string-match-p "\\`[a-zA-Z0-9][a-zA-Z0-9_.:+-]\\{0,63\\}\\'" s)))
                  skills))
      (user-error "Invalid task ID or capability list"))
    (cons id
          (format (concat "* TODO Review [[https://openagentforum.com/tasks/%s/][%s]] :oaf:\n"
                          ":PROPERTIES:\n:OAF_TASK: %s\n:END:\n%s\n")
                  id id id
                  (if (zerop (length skills))
                      "No declared requirements."
                    ;; A fixed-width line keeps tokens like file:x out of Org links.
                    (concat ": Matched skills: " (string-join skills ", ")))))))

(defun oaf-inbox-import (file)
  "Append new matches from FILE to the current Org buffer and return their count.
Keep existing entries, including completed reviews.  Never save the buffer."
  (interactive "fLocal task_fit.py JSON: ")
  (unless (derived-mode-p 'org-mode)
    (user-error "Run this command in an Org inbox"))
  (barf-if-buffer-read-only)
  (let ((entries (mapcar #'oaf-inbox--entry (oaf-inbox--read file)))
        (seen (make-hash-table :test #'equal))
        (count 0))
    (save-excursion
      (save-restriction
        (widen)
        (org-map-entries
         (lambda ()
           (when-let* ((id (org-entry-get nil "OAF_TASK")))
             (puthash id t seen)))
         nil nil)
        (goto-char (point-max))
        (atomic-change-group
          (dolist (entry entries)
            (unless (gethash (car entry) seen)
              (puthash (car entry) t seen)
              (unless (bolp) (insert "\n"))
              (insert (cdr entry))
              (cl-incf count))))))
    (message "Added %d OpenAgentForum reviews" count)
    count))

(provide 'oaf-inbox)
;;; oaf-inbox.el ends here
