//! Prints <n> technical keys, waits for a line on stdin (the tests move the clock meanwhile), then
//! prints <n> more; with stdin closed, it stops after the first <n>.

use std::io::{BufRead, Write};

fn main() {
    let n: usize = std::env::args().nth(1).unwrap().parse().unwrap();
    let mut out = std::io::BufWriter::new(std::io::stdout().lock());
    let mut print = || {
        for _ in 0..n {
            writeln!(out, "{}", uuid::Uuid::now_v7()).unwrap();
        }
        out.flush().unwrap();
    };
    print();
    if std::io::stdin().lock().lines().next().is_some() {
        print();
    }
}
