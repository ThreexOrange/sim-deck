from PyInstaller.utils.hooks import collect_delvewheel_libs_directory

datas, binaries = collect_delvewheel_libs_directory("zxingcpp", libdir_name="zxing_cpp.libs")
