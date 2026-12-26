package dev.gtnh.data;

import static dev.gtnh.data.Jsons.object;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import forestry.api.genetics.AlleleManager;
import forestry.api.genetics.IAllele;
import forestry.api.genetics.IMutation;
import forestry.api.genetics.ISpeciesRoot;
import java.io.IOException;
import java.lang.reflect.Method;
import net.minecraft.item.Item;
import net.minecraft.item.ItemStack;
import net.minecraftforge.fluids.Fluid;
import net.minecraftforge.fluids.FluidStack;
import scala.Tuple2;
import scala.collection.Iterator;
import scala.collection.Map;
import scala.collection.Set;

/** Reads the Scala registries and static machine settings from the installed Gendustry mod. */
final class GendustryCapture {
    private static final String ROOT = "net.bdew.gendustry.";
    private final NativeCapture capture;

    GendustryCapture(NativeCapture capture) { this.capture = capture; }

    void capture() throws IOException {
        for (String machine : new String[] {"extractor", "sampler", "mutatron"}) {
            String family = "gendustry:" + machine;
            try {
                Class<?> type = Class.forName(ROOT + "machines." + machine + ".Machine"
                    + Character.toUpperCase(machine.charAt(0)) + machine.substring(1));
                JsonObject tuning = object("enabled", read(type, "enabled"), "mj_per_item", read(type, "mjPerItem"),
                    "labware_consume_chance", read(type, "labwareConsumeChance"));
                if (machine.equals("extractor")) extractor(family, tuning);
                if (machine.equals("sampler")) sampler(family, tuning);
                if (machine.equals("mutatron")) mutatron(family, tuning, type);
            } catch (ReflectiveOperationException error) {
                throw new IOException("Cannot read " + family + " registry", error);
            }
        }
    }

    private static Object read(Object owner, String method) throws ReflectiveOperationException {
        if (owner instanceof Class<?> type) return type.getMethod(method).invoke(null);
        return owner.getClass().getMethod(method).invoke(owner);
    }

    @SuppressWarnings("unchecked")
    private static Map<Object, ?> registry(Class<?> owner, String name) throws ReflectiveOperationException {
        return (Map<Object, ?>) read(owner, name);
    }

    private static Fluid fluid(String name) throws ReflectiveOperationException {
        return (Fluid) read(Class.forName(ROOT + "config.Fluids"), name);
    }

    private void extractor(String family, JsonObject tuning) throws ReflectiveOperationException, IOException {
        Class<?> sources = Class.forName(ROOT + "fluids.LiquidDNASources");
        Fluid dna = fluid("dna");
        Iterator<?> items = registry(sources, "values").iterator();
        int count = 0;
        while (items.hasNext()) {
            Tuple2<?, ?> row = (Tuple2<?, ?>) items.next();
            Iterator<?> values = ((Map<?, ?>) row._2()).iterator();
            while (values.hasNext()) {
                Tuple2<?, ?> value = (Tuple2<?, ?>) values.next();
                int meta = (Integer) value._1();
                int amount = (Integer) value._2();
                RecipeDeclaration entry = new RecipeDeclaration(capture, row._1());
                entry.conditions.add("machine", tuning);
                entry.conditions.addProperty("metadata_key", meta);
                entry.input("dna_source", new ItemStack((Item) row._1(), 1, meta));
                entry.output(new FluidStack(dna, amount));
                entry.emit(family, "DNA Extractor", sources.getName() + ".values", count++);
            }
        }
        capture.coverage(family, "partial", count, "LiquidDNASources keys. Exact metadata takes precedence over wildcard 32767");
    }

    private void sampler(String family, JsonObject tuning) throws ReflectiveOperationException, IOException {
        Class<?> cache = Class.forName(ROOT + "misc.GeneticsCache");
        Method product = Class.forName(ROOT + "items.GeneSample").getMethod("newStack",
            Class.forName(ROOT + "forestry.GeneSampleInfo"));
        Iterator<?> samples = ((Set<?>) read(cache, "geneSamples")).iterator();
        Map<Object, ?> species = registry(cache, "speciesChromosomes");
        int count = 0;
        while (samples.hasNext()) {
            Object info = samples.next();
            RecipeDeclaration entry = new RecipeDeclaration(capture, info);
            entry.conditions.add("machine", tuning);
            entry.conditions.addProperty("root", ((ISpeciesRoot) read(info, "root")).getUID());
            entry.conditions.addProperty("chromosome", (Integer) read(info, "chromosome"));
            entry.conditions.addProperty("allele", ((IAllele) read(info, "allele")).getUID());
            JsonArray uids = new JsonArray();
            Iterator<?> contributors = ((Set<?>) species.apply(info)).iterator();
            while (contributors.hasNext()) uids.add(new com.google.gson.JsonPrimitive(((IAllele) contributors.next()).getUID()));
            entry.conditions.add("species", uids);
            entry.output(product.invoke(null, info));
            entry.emit(family, "Genetic Sampler", cache.getName() + ".geneSamples", count++);
        }
        capture.coverage(family, "partial", count, "GeneticsCache alleles and contributing species. Actual selection depends on the genome and random draws");
    }

    private void mutatron(String family, JsonObject tuning, Class<?> machine) throws ReflectiveOperationException, IOException {
        int amount = (Integer) read(machine, "mutagenPerItem");
        FluidStack mutagen = new FluidStack(fluid("mutagen"), amount);
        tuning.addProperty("secret_chance", (Number) read(machine, "secretChance"));
        tuning.addProperty("degrade_chance_natural", (Number) read(machine, "degradeChanceNatural"));
        tuning.addProperty("death_chance_artificial", (Number) read(machine, "deathChanceArtificial"));
        Map<Object, ?> overrides = registry(machine, "mutatronOverrides");
        int count = 0;
        for (ISpeciesRoot root : AlleleManager.alleleRegistry.getSpeciesRoot().values()) {
            for (IMutation mutation : root.getMutations(false)) {
                IAllele[] template = mutation.getTemplate();
                String uid = template[mutation.getRoot().getKaryotypeKey().ordinal()].getUID();
                RecipeDeclaration entry = new RecipeDeclaration(capture, mutation);
                entry.conditions.add("machine", tuning);
                entry.conditions.addProperty("root", mutation.getRoot().getUID());
                entry.conditions.addProperty("parent_0", mutation.getAllele0().getUID());
                entry.conditions.addProperty("parent_1", mutation.getAllele1().getUID());
                entry.conditions.addProperty("result_species", uid);
                entry.conditions.addProperty("mutation_setting", overrides.apply(uid).toString());
                entry.conditions.addProperty("secret", mutation.isSecret());
                entry.conditions.addProperty("forestry_base_chance", mutation.getBaseChance());
                entry.input("mutagen", mutagen);
                entry.emit(family, "Mutatron", "ISpeciesRoot.getMutations(false)", count++);
            }
        }
        capture.coverage(family, "partial", count, "Forestry mutations with Mutatron overrides including disabled rules. No breeding probability is used as yield");
    }
}
