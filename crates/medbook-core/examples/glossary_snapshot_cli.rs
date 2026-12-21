use std::env;
use std::fs;
use std::path::PathBuf;
use std::process;

use medbook_core::db::StudioDb;
use medbook_core::glossary::{
    build_effective_snapshot, import_workspace_glossaries, publish_glossaries,
};
use medbook_core::ir::profile::LanguageVariant;
use serde_json::json;

const SNAPSHOT_TARGETS: &[(&str, LanguageVariant, Option<&str>)] = &[
    ("mgh_10th_snapshot.json", LanguageVariant::Us, Some("mgh_10th")),
    ("oxford_5th_snapshot.json", LanguageVariant::Uk, Some("oxford_5th")),
    ("morgan_7th_snapshot.json", LanguageVariant::Us, Some("morgan_7th")),
    ("barash_9th_snapshot.json", LanguageVariant::Us, Some("barash_9th")),
    ("jaffe_6th_snapshot.json", LanguageVariant::Us, Some("jaffe_6th")),
    ("miller_10th_snapshot.json", LanguageVariant::Us, Some("miller_10th")),
    ("hadzic_3rd_snapshot.json", LanguageVariant::Us, Some("hadzic_3rd")),
    ("global_us_snapshot.json", LanguageVariant::Us, None),
    ("global_uk_snapshot.json", LanguageVariant::Uk, None),
];

fn print_usage() {
    eprintln!(
        "Usage: glossary_snapshot_cli --workspace <dir> [--db <sqlite_path>] [--publish] [--snapshot-dir <dir>]"
    );
}

fn main() {
    let mut workspace: Option<PathBuf> = None;
    let mut db_path: Option<PathBuf> = None;
    let mut snapshot_dir: Option<PathBuf> = None;
    let mut do_publish = false;

    let mut args = env::args().skip(1);
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--workspace" => {
                workspace = args.next().map(PathBuf::from);
            }
            "--db" => {
                db_path = args.next().map(PathBuf::from);
            }
            "--snapshot-dir" => {
                snapshot_dir = args.next().map(PathBuf::from);
            }
            "--publish" => {
                do_publish = true;
            }
            "-h" | "--help" => {
                print_usage();
                process::exit(0);
            }
            other => {
                eprintln!("Unknown argument: {other}");
                print_usage();
                process::exit(2);
            }
        }
    }

    let Some(workspace) = workspace else {
        eprintln!("Missing required --workspace <dir>");
        print_usage();
        process::exit(2);
    };

    if let Err(err) = run(workspace, db_path, snapshot_dir, do_publish) {
        eprintln!("Error: {err}");
        process::exit(1);
    }
}

fn run(
    workspace: PathBuf,
    db_path: Option<PathBuf>,
    snapshot_dir: Option<PathBuf>,
    do_publish: bool,
) -> Result<(), Box<dyn std::error::Error>> {
    let mut db = match db_path {
        Some(path) => StudioDb::open(&path)?,
        None => StudioDb::open_in_memory()?,
    };

    let import_summary = import_workspace_glossaries(&workspace, &mut db)?;

    let mut snapshots_written: Vec<String> = Vec::new();
    if let Some(dir) = snapshot_dir {
        fs::create_dir_all(&dir)?;
        for (filename, variant, book_id) in SNAPSHOT_TARGETS {
            let snapshot = build_effective_snapshot(&db, *variant, *book_id)?;
            let out_path = dir.join(filename);
            let json_str = serde_json::to_string_pretty(&snapshot)?;
            fs::write(&out_path, json_str)?;
            snapshots_written.push(out_path.to_string_lossy().into_owned());
        }
    }

    let publish_result = if do_publish {
        Some(publish_glossaries(&workspace, &db, true)?)
    } else {
        None
    };

    let output = json!({
        "workspace": workspace.to_string_lossy(),
        "import": import_summary,
        "snapshots_written": snapshots_written,
        "publish": publish_result,
    });
    println!("{}", serde_json::to_string_pretty(&output)?);
    Ok(())
}
