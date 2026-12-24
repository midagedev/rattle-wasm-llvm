pub fn twice(name: &str) -> String {
    format!("{0} {0}", greet::greeting(name))
}
