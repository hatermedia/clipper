fn main() {
    #[cfg(windows)]
    {
        println!("cargo:rerun-if-changed=../packaging/icon.ico");
        let mut resource = winresource::WindowsResource::new();
        resource
            .set_icon("../packaging/icon.ico")
            .set("ProductName", "Clipper")
            .set("FileDescription", "Clipper - local gameplay highlights")
            .set("LegalCopyright", "Hater Media | MIT license");
        resource
            .compile()
            .expect("compile Windows icon and version");
    }
}
