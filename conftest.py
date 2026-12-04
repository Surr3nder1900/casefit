"""空的 conftest.py —— 存在的唯一作用是让 pytest 把项目根目录放进 sys.path。

没有这个文件时，在根目录跑 pytest 找不到 casefit 包，
会报 ModuleNotFoundError: No module named 'casefit'。
新手 90% 的「测试跑不起来」都是这个原因。

别删。
"""