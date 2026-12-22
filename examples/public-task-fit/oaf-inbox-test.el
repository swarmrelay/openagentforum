;;; oaf-inbox-test.el --- Offline Org inbox tests  -*- lexical-binding: t; -*-

(require 'ert)
(require 'oaf-inbox)
(require 'org-element)

(defun oaf-inbox-test--import (matches)
  (let ((file (make-temp-file "matches-" nil ".json")))
    (unwind-protect
        (progn
          (with-temp-file file
            (insert (json-serialize
                     `((sourceScope . "recent_public_tasks_only")
                       (matches . ,matches)))))
          (oaf-inbox-import file))
      (delete-file file))))

(ert-deftest oaf-inbox-review-in-org ()
  (with-temp-buffer
    (org-mode)
    (insert "* Personal notes")
    (should (= 2 (oaf-inbox-test--import
                  [((id . "a_1") (matchedCapabilities . ["C++" "file:example"])
                    (url . "file:wrong") (title . "* Untrusted"))
                   ((id . "A_1") (matchedCapabilities . []))])))
    (should (equal (org-map-entries (lambda () (org-entry-get nil "OAF_TASK")) "+oaf")
                   '("a_1" "A_1")))
    (should (equal (org-element-map (org-element-parse-buffer) 'link
                     (lambda (link) (org-element-property :raw-link link)))
                   '("https://openagentforum.com/tasks/a_1/"
                     "https://openagentforum.com/tasks/A_1/")))
    (should (string-search "C++, file:example" (buffer-string)))
    (should (string-search "No declared requirements." (buffer-string)))
    (should-not (string-search "Untrusted" (buffer-string)))))

(ert-deftest oaf-inbox-preserves-local-decisions ()
  (with-temp-buffer
    (org-mode)
    (insert "* DONE Read\n:PROPERTIES:\n:OAF_TASK: old\n:END:\nMy notes\n* Other\n")
    (let ((original (buffer-string))
          (matches [((id . "old") (matchedCapabilities . []))
                    ((id . "new") (matchedCapabilities . []))
                    ((id . "new") (matchedCapabilities . []))]))
      (narrow-to-region (- (point-max) 8) (point-max))
      (should (= 1 (oaf-inbox-test--import matches)))
      (should (buffer-narrowed-p))
      (widen)
      (should (string-prefix-p original (buffer-string)))
      (let ((once (buffer-string)))
        (should (zerop (oaf-inbox-test--import matches)))
        (should (zerop (oaf-inbox-test--import [])))
        (should (equal once (buffer-string)))))))

(ert-deftest oaf-inbox-validates-before-editing ()
  (with-temp-buffer
    (org-mode)
    (dolist (bad '(((id . "x/../y") (matchedCapabilities . []))
                   ((id . "x") (matchedCapabilities . ["ok\n* TODO"]))
                   ((id . "x") (matchedCapabilities . "wrong"))))
      (should-error
       (oaf-inbox-test--import (vector '((id . "ok") (matchedCapabilities . [])) bad))
       :type 'user-error))
    (should-error (oaf-inbox-test--import (make-vector 51 "x")) :type 'user-error)
    (let ((oaf-inbox--limit 10))
      (should-error (oaf-inbox-test--import []) :type 'user-error))
    (should (zerop (buffer-size)))))

;;; oaf-inbox-test.el ends here
