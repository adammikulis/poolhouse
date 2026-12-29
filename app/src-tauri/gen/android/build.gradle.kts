// Every plugin's version comes from buildSrc, which reads gradle/libs.versions.toml.
tasks.register("clean").configure {
    delete("build")
}
