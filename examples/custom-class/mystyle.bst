ENTRY { author title year } {} { label }
FUNCTION {book} { "\bibitem{" write$ cite$ write$ "}" write$ newline$ author write$ ". " write$ title write$ ", " write$ year write$ "." write$ newline$ }
READ
FUNCTION {begin.bib} { "\begin{thebibliography}{9}" write$ newline$ }
FUNCTION {end.bib} { "\end{thebibliography}" write$ newline$ }
EXECUTE {begin.bib}
ITERATE {call.type$}
EXECUTE {end.bib}
